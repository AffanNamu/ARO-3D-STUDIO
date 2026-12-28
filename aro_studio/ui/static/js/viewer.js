// Interactive 3D viewer (three.js, vendored). Asset convention: metres, +Y up, +Z forward, +X = vehicle left.
//
// View modes follow what Sketchfab's model inspector, Tripo and Meshy offer: the final textured look, the unlit base colour
// (albedo), a plain solid grey, a clay matcap, a hidden-line wireframe, surface normals and a UV checker. A wire overlay can
// sit on top of any mode. The camera orbits all the way round, including underneath; the grid and ground shadow hide while
// the camera is below the ground so the underside reads cleanly.
import * as THREE from '../vendor/three-viewer.min.js';

const LOD_RE = /_LOD(\d+)$/;

export const VIEW_MODES = [
  { id: 'textured', label: 'Textured', key: '1', hint: 'Final look: materials, textures and lighting' },
  { id: 'basecolor', label: 'Base colour', key: '2', hint: 'Unlit base colour (albedo): the texture with no lighting' },
  { id: 'solid', label: 'Solid', key: '3', hint: 'Plain grey surface: shape only' },
  { id: 'clay', label: 'Clay', key: '4', hint: 'Clay matcap: shows dents, bumps and silhouette' },
  { id: 'wireframe', label: 'Wireframe', key: '5', hint: 'Hidden-line wireframe: the triangles you can see' },
  { id: 'normals', label: 'Normals', key: '6', hint: 'Surface normal directions as colour' },
  { id: 'uv', label: 'UV checker', key: '7', hint: 'Checker grid: stretching and seams in the UV layout' },
];
const MODE_ALIASES = { pbr: 'textured', normal: 'normals', albedo: 'basecolor' };
export const BACKGROUNDS = {
  dark: '',
  studio: 'radial-gradient(1200px 800px at 50% 35%, #5a636e, #23282f 70%)',
  light: 'radial-gradient(1200px 800px at 50% 35%, #ffffff, #c8ccd2 75%)',
};

function makeClayMatcap() {
  // A warm, slightly glossy clay ball lit from the upper left, like a sculpting app's default matcap.
  const s = 256, c = document.createElement('canvas'); c.width = c.height = s;
  const g = c.getContext('2d');
  g.fillStyle = '#2a1e18'; g.fillRect(0, 0, s, s);
  const body = g.createRadialGradient(s * 0.38, s * 0.32, s * 0.02, s * 0.5, s * 0.5, s * 0.5);
  body.addColorStop(0.0, '#f4dccb'); body.addColorStop(0.25, '#d9a98c'); body.addColorStop(0.6, '#a26f55');
  body.addColorStop(0.88, '#5f3e31'); body.addColorStop(1.0, '#3a2720');
  g.beginPath(); g.arc(s / 2, s / 2, s / 2, 0, Math.PI * 2); g.fillStyle = body; g.fill();
  const rim = g.createRadialGradient(s / 2, s / 2, s * 0.40, s / 2, s / 2, s * 0.5);
  rim.addColorStop(0, 'rgba(255,214,190,0)'); rim.addColorStop(0.85, 'rgba(255,214,190,0)'); rim.addColorStop(1, 'rgba(255,214,190,0.28)');
  g.beginPath(); g.arc(s / 2, s / 2, s / 2, 0, Math.PI * 2); g.fillStyle = rim; g.fill();
  const spec = g.createRadialGradient(s * 0.33, s * 0.27, 0, s * 0.33, s * 0.27, s * 0.12);
  spec.addColorStop(0, 'rgba(255,255,255,0.55)'); spec.addColorStop(1, 'rgba(255,255,255,0)');
  g.fillStyle = spec; g.fillRect(0, 0, s, s);
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t;
}

function makeUvChecker() {
  // 8 x 8 labelled cells (A1..H8) on a rainbow ramp, each with an inner checker, so stretching, flips and seams show.
  const s = 1024, n = 8, cell = s / n, c = document.createElement('canvas'); c.width = c.height = s;
  const g = c.getContext('2d');
  for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) {
    const hue = Math.round(((x + y * n) / (n * n)) * 300);
    g.fillStyle = `hsl(${hue} 62% 52%)`; g.fillRect(x * cell, y * cell, cell, cell);
    g.fillStyle = `hsl(${hue} 62% 38%)`;
    for (let j = 0; j < 4; j++) for (let i = 0; i < 4; i++) if ((i + j) % 2) g.fillRect(x * cell + i * cell / 4, y * cell + j * cell / 4, cell / 4, cell / 4);
    g.fillStyle = 'rgba(255,255,255,0.92)'; g.font = `700 ${cell * 0.3}px system-ui, sans-serif`; g.textAlign = 'center'; g.textBaseline = 'middle';
    g.fillText(`${'ABCDEFGH'[x]}${n - y}`, x * cell + cell / 2, y * cell + cell / 2);
  }
  g.strokeStyle = 'rgba(255,255,255,0.85)'; g.lineWidth = 3;
  for (let i = 0; i <= n; i++) { g.beginPath(); g.moveTo(i * cell, 0); g.lineTo(i * cell, s); g.stroke(); g.beginPath(); g.moveTo(0, i * cell); g.lineTo(s, i * cell); g.stroke(); }
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; t.wrapS = t.wrapT = THREE.RepeatWrapping; t.anisotropy = 4; return t;
}

export class Viewer {
  constructor(container) {
    this.container = container;
    this.ok = true;
    try {
      this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, preserveDrawingBuffer: true });
    } catch (e) { this.ok = false; this.error = e; return; }
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = THREE.NeutralToneMapping; // Khronos PBR Neutral: keeps base colours faithful
    this.renderer.toneMappingExposure = 1.0;
    this.renderer.shadowMap.enabled = true; this.renderer.shadowMap.type = THREE.PCFShadowMap;
    this.canvas = this.renderer.domElement; this.canvas.className = 'viewer'; this.canvas.tabIndex = 0;
    this.canvas.setAttribute('aria-label', '3D viewport: drag to orbit (all the way round, underneath too), right-drag or two fingers to pan, scroll or pinch to zoom, double-click to focus a point, keys 1 to 7 switch view mode');
    container.append(this.canvas);
    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(35, 1, 0.05, 500);
    this.controls = new THREE.OrbitControls(this.camera, this.canvas);
    this.controls.enableDamping = true; this.controls.dampingFactor = 0.12; this.controls.screenSpacePanning = true;
    this.controls.minPolarAngle = 0; this.controls.maxPolarAngle = Math.PI; // full orbit: over the top and underneath
    this.controls.autoRotateSpeed = 1.6;
    this.controls.addEventListener('change', () => this.requestRender());
    const pmrem = new THREE.PMREMGenerator(this.renderer);
    this.env = pmrem.fromScene(new THREE.RoomEnvironment(), 0.04).texture; pmrem.dispose();
    this.scene.environment = this.env; this.scene.environmentIntensity = 0.7;
    this.key = new THREE.DirectionalLight(0xffffff, 1.4); this.scene.add(this.key, this.key.target);
    this.key.castShadow = true; this.key.shadow.mapSize.set(2048, 2048);
    this.fill = new THREE.HemisphereLight(0xbfd4ff, 0x30343a, 0.35); this.scene.add(this.fill);
    this.light = { key: 1.4, env: 0.7, azimuth: 35, exposure: 1.0 };
    this.root = null; this.lodNodes = new Map(); this.collisionGroup = null;
    this.overlays = new THREE.Group(); this.scene.add(this.overlays);
    this.markers = new THREE.Group(); this.markers.name = 'Markers'; this.scene.add(this.markers); // marked spots (mark.js); never cleared by overlays
    this.gridObj = null; this.groundObj = null; this.bboxObj = null; this.colHelpers = null; this.rigHelpers = null;
    this.flags = { wire: false, grid: true, shadow: true, bbox: false, collision: false, rig: false, shading: 'textured', turntable: false };
    this.background = 'dark';
    this.lod = 0; this.fileSize = 0; this.radius = 5; this.center = new THREE.Vector3(); this.groundY = 0;
    this.origMaterials = new Map(); this.modeMats = new Map(); this.wireMeshes = []; this.dirty = true;
    this.onState = null; // called after a mode or toggle changes (keyboard included), so a toolbar can mirror the state
    this.raycaster = new THREE.Raycaster();
    this.canvas.addEventListener('dblclick', (e) => this.focusAt(e));
    this.canvas.addEventListener('keydown', (e) => this.onKey(e));
    this.ro = new ResizeObserver(() => this.resize()); this.ro.observe(container);
    this.resize(); this.loop();
  }

  resize() {
    if (!this.ok) return;
    const w = Math.max(10, this.container.clientWidth), h = Math.max(10, this.container.clientHeight);
    this.renderer.setSize(w, h, false); this.camera.aspect = w / h; this.camera.updateProjectionMatrix(); this.requestRender();
  }
  requestRender() { this.dirty = true; }
  loop() {
    if (!this.ok || this.disposed) return;
    this.controls.update(); // damping and turntable; emits 'change' (and so a render) only when the camera moved
    if (this.dirty) { this.dirty = false; this.renderNow(); }
    this.raf = requestAnimationFrame(() => this.loop());
  }
  renderNow() {
    this.updateLight();
    // Below the ground the grid and the shadow catcher would only hide the underside, so they step aside.
    const above = this.camera.position.y >= this.groundY - this.radius * 0.002;
    if (this.gridObj) this.gridObj.visible = above;
    if (this.groundObj) this.groundObj.visible = above;
    this.renderer.render(this.scene, this.camera);
  }
  updateLight() {
    const a = THREE.MathUtils.degToRad(this.light.azimuth), r = Math.max(this.radius, 1) * 2;
    this.key.position.set(this.center.x + Math.sin(a) * r, this.center.y + r, this.center.z + Math.cos(a) * r);
    this.key.target.position.copy(this.center); this.key.intensity = this.light.key;
    this.scene.environmentIntensity = this.light.env; this.renderer.toneMappingExposure = this.light.exposure;
  }

  async load(arrayBuffer) {
    this.clearModel(); this.fileSize = arrayBuffer.byteLength;
    const gltf = await new Promise((res, rej) => new THREE.GLTFLoader().parse(arrayBuffer, '', res, rej));
    this.root = gltf.scene; this.scene.add(this.root);
    this.lodNodes.clear(); this.origMaterials.clear(); this.modeMats.clear(); this.collisionGroup = null;
    this.root.traverse((o) => {
      if (o.name === 'Collision') this.collisionGroup = o;
      const m = LOD_RE.exec(o.name || '');
      if (m && o.isMesh && !this.insideCollision(o)) { const n = Number(m[1]); if (!this.lodNodes.has(n)) this.lodNodes.set(n, []); this.lodNodes.get(n).push(o); }
      if (o.isMesh) { o.frustumCulled = true; this.origMaterials.set(o, o.material); if (!this.insideCollision(o)) { o.castShadow = true; o.receiveShadow = true; } }
    });
    this.meta = (this.root.userData && this.root.userData.aro_studio) || (this.root.children[0]?.userData?.aro_studio) || null;
    if (!this.meta) this.root.traverse((o) => { if (!this.meta && o.userData?.aro_studio) this.meta = o.userData.aro_studio; });
    this.buildWireMeshes();
    this.lod = 0; this.applyLod(); this.applyCollision(); this.applyShading(); this.frame(); this.buildOverlays();
    return this.stats();
  }
  insideCollision(o) { for (let p = o; p; p = p.parent) if (p.name === 'Collision') return true; return false; }
  get lodLevels() { return [...this.lodNodes.keys()].sort((a, b) => a - b); }

  clearModel() {
    if (this.root) { this.scene.remove(this.root); this.root.traverse((o) => { o.geometry?.dispose?.(); }); this.root = null; }
    for (const m of this.modeMats.values()) m.dispose?.();
    this.modeMats.clear(); this.wireMeshes = [];
    this.overlays.clear(); this.gridObj = this.groundObj = this.bboxObj = this.colHelpers = this.rigHelpers = null;
  }

  visibleVisuals() {
    const out = []; if (!this.root) return out;
    this.root.traverse((o) => { if (o.isMesh && !o.userData.aroOverlay && !this.insideCollision(o) && this.effectiveVisible(o)) out.push(o); });
    return out;
  }
  effectiveVisible(o) { for (let p = o; p; p = p.parent) if (!p.visible) return false; return true; }

  bounds() { const b = new THREE.Box3(); for (const m of this.visibleVisuals()) b.expandByObject(m); return b; }
  frame() {
    this.root?.updateMatrixWorld(true);
    const b = this.bounds(); if (b.isEmpty()) return;
    const sph = b.getBoundingSphere(new THREE.Sphere()); this.radius = sph.radius; this.center.copy(sph.center); this.groundY = Math.min(0, b.min.y);
    this.camera.near = Math.max(0.01, sph.radius / 200); this.camera.far = sph.radius * 60; this.camera.updateProjectionMatrix();
    this.controls.target.copy(this.center); this.controls.maxDistance = sph.radius * 20; this.controls.minDistance = sph.radius * 0.05;
    const sc = this.key.shadow.camera, e = sph.radius * 1.6;
    sc.left = -e; sc.right = e; sc.top = e; sc.bottom = -e; sc.near = sph.radius * 0.1; sc.far = sph.radius * 8; sc.updateProjectionMatrix();
    this.key.shadow.bias = -0.0004; this.key.shadow.normalBias = sph.radius * 0.004; this.key.shadow.radius = 4;
    this.setView('iso');
  }
  setView(name) {
    if (!this.ok) return;
    const d = (this.radius / Math.sin(THREE.MathUtils.degToRad(this.camera.fov / 2))) * 1.05;
    const dirs = {
      front: [0, 0, 1], rear: [0, 0, -1], left: [1, 0, 0], right: [-1, 0, 0], top: [0, 1, 0.0001], bottom: [0, -1, 0.0001], iso: [0.75, 0.4, 0.85],
      under: [0.7, -0.55, 0.85], // three-quarter view from below: underside and one side together
    };
    const v = new THREE.Vector3(...(dirs[name] || dirs.iso)).normalize().multiplyScalar(d);
    this.camera.position.copy(this.center).add(v); this.camera.up.set(0, 1, 0); this.controls.target.copy(this.center);
    const damp = this.controls.enableDamping; this.controls.enableDamping = false; this.controls.update(); this.controls.enableDamping = damp; // no drift after a jump
    this.requestRender();
  }
  reset() { this.frame(); }

  focusAt(e) {
    // Double-click a point on the model to orbit around it; double-click empty space to re-centre on the whole model.
    if (!this.root) return;
    const r = this.canvas.getBoundingClientRect();
    const p = new THREE.Vector2(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    this.raycaster.setFromCamera(p, this.camera);
    const hit = this.raycaster.intersectObjects(this.visibleVisuals(), false)[0];
    const to = hit ? hit.point : this.center;
    const delta = to.clone().sub(this.controls.target);
    this.camera.position.add(delta); this.controls.target.copy(to); this.controls.update(); this.requestRender();
  }
  // The surface point under a screen position: { point, normal (outward, world), uv, object } or null. The model's root carries no
  // transform, so world coordinates are the model's own (metres, +Y up), the frame the Studio's operations use.
  pick(clientX, clientY) {
    if (!this.root) return null;
    const r = this.canvas.getBoundingClientRect();
    const p = new THREE.Vector2(((clientX - r.left) / r.width) * 2 - 1, -((clientY - r.top) / r.height) * 2 + 1);
    this.root.updateMatrixWorld(true);
    this.raycaster.setFromCamera(p, this.camera);
    const hit = this.raycaster.intersectObjects(this.visibleVisuals(), false).find((x) => x.face && !/^Decal_/.test(x.object.name || ''));
    if (!hit) return null;
    const n = hit.face.normal.clone().transformDirection(hit.object.matrixWorld).normalize();
    const toEye = this.camera.position.clone().sub(hit.point);
    if (n.dot(toEye) < 0) n.negate(); // a tap always marks the side the person is looking at
    return { point: hit.point.clone(), normal: n, uv: hit.uv ? hit.uv.clone() : null, object: hit.object };
  }
  // The base colour (sRGB 0-255) of the texture under a pick, or null when the surface has no colour map.
  colourAt(hit) {
    const map = hit?.object?.material?.map;
    const img = map?.image;
    if (!img || !hit.uv) return null;
    this.colourCanvas ??= new Map();
    let c = this.colourCanvas.get(img);
    if (!c) {
      c = document.createElement('canvas'); c.width = img.width; c.height = img.height;
      c.getContext('2d', { willReadFrequently: true }).drawImage(img, 0, 0); this.colourCanvas.set(img, c);
    }
    const uv = hit.uv.clone(); map.transformUv(uv);
    const x = Math.min(c.width - 1, Math.max(0, Math.floor(uv.x * c.width))), y = Math.min(c.height - 1, Math.max(0, Math.floor(uv.y * c.height)));
    const d = c.getContext('2d').getImageData(x, y, 1, 1).data;
    return [d[0], d[1], d[2]];
  }
  frameAt(point, radius) {
    // move the camera to look at one spot from where it is now, closer in
    const dir = this.camera.position.clone().sub(this.controls.target).normalize();
    this.controls.target.copy(point); this.camera.position.copy(point).add(dir.multiplyScalar(Math.max(radius, this.radius * 0.15)));
    this.controls.update(); this.requestRender();
  }

  onKey(e) {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const k = e.key.toLowerCase();
    const mode = VIEW_MODES.find((m) => m.key === k);
    if (mode) this.set('shading', mode.id);
    else if (k === 'w') this.set('wire', !this.flags.wire);
    else if (k === 't') this.set('turntable', !this.flags.turntable);
    else if (k === 'f' || k === 'r') this.reset();
    else if (k === 'b') this.setView('bottom');
    else return;
    e.preventDefault();
  }

  applyLod() {
    if (!this.lodNodes.size) return;
    for (const [lv, nodes] of this.lodNodes) for (const n of nodes) n.visible = lv === this.lod;
    this.requestRender();
  }
  setLod(n) { this.lod = n; this.applyLod(); this.buildOverlays(); }
  applyCollision() {
    if (!this.collisionGroup) return;
    this.collisionGroup.visible = this.flags.collision;
    this.collisionGroup.traverse((o) => { if (o.isMesh) { o.material = this.colMat ||= new THREE.MeshBasicMaterial({ color: 0x3ddc97, wireframe: true, transparent: true, opacity: 0.8, depthTest: false }); o.renderOrder = 10; o.castShadow = false; } });
    this.requestRender();
  }

  // ---------------------------------------------------------------- view modes
  get mode() { return this.flags.shading; }
  modeMaterial(mode, orig, mesh) {
    if (mode === 'textured') return orig;
    const key = `${mode}:${orig.uuid}:${mesh.geometry.attributes.uv ? 'uv' : 'nouv'}`; if (this.modeMats.has(key)) return this.modeMats.get(key);
    const side = orig.side ?? THREE.FrontSide; let m;
    if (mode === 'basecolor') {
      m = new THREE.MeshBasicMaterial({ map: orig.map || null, color: orig.color ? orig.color.clone() : 0xffffff, vertexColors: !!orig.vertexColors, side, transparent: !!orig.transparent, opacity: orig.opacity ?? 1, alphaTest: orig.alphaTest || 0, toneMapped: false });
    } else if (mode === 'solid') {
      m = new THREE.MeshStandardMaterial({ color: 0xc4c8ce, roughness: 0.58, metalness: 0.0, side });
    } else if (mode === 'clay') {
      m = new THREE.MeshMatcapMaterial({ matcap: this.clayTex ||= makeClayMatcap(), side });
    } else if (mode === 'wireframe') {
      m = new THREE.MeshBasicMaterial({ color: 0x161b22, side });
    } else if (mode === 'normals') {
      m = new THREE.MeshNormalMaterial({ side });
    } else if (mode === 'uv') {
      m = mesh.geometry.attributes.uv
        ? new THREE.MeshStandardMaterial({ map: this.uvTex ||= makeUvChecker(), roughness: 0.85, metalness: 0, side })
        : new THREE.MeshStandardMaterial({ color: 0x8a5cf6, roughness: 0.7, side }); // no UVs: a flat colour says so plainly
    } else return orig;
    m.name = `${mode} view`; this.modeMats.set(key, m); return m;
  }
  applyShading() {
    const mode = MODE_ALIASES[this.flags.shading] || this.flags.shading; this.flags.shading = mode;
    for (const [mesh, orig] of this.origMaterials) {
      if (this.insideCollision(mesh)) continue;
      mesh.material = Array.isArray(orig) ? orig.map((o) => this.modeMaterial(mode, o, mesh)) : this.modeMaterial(mode, orig, mesh);
    }
    this.applyWire();
  }

  buildWireMeshes() {
    // One wire child per visual mesh, sharing its geometry, so the overlay follows LOD visibility for free.
    this.wireMeshes = [];
    const meshes = []; this.root.traverse((o) => { if (o.isMesh && !this.insideCollision(o)) meshes.push(o); });
    for (const mesh of meshes) {
      const w = new THREE.Mesh(mesh.geometry, this.wireMat ||= new THREE.MeshBasicMaterial({ wireframe: true, transparent: true, depthWrite: false, toneMapped: false }));
      w.userData.aroOverlay = true; w.castShadow = false; w.receiveShadow = false; w.visible = false; w.renderOrder = 2; w.raycast = () => {};
      mesh.add(w); this.wireMeshes.push(w);
    }
  }
  applyWire() {
    const hiddenLine = this.mode === 'wireframe', show = hiddenLine || this.flags.wire;
    if (this.wireMat) {
      // light lines on the dark hidden-line surface; fainter lines over the other modes (as Sketchfab draws them)
      if (hiddenLine) { this.wireMat.color.set(0x8cc4ff); this.wireMat.opacity = 0.75; }
      else if (this.mode === 'textured' || this.mode === 'basecolor') { this.wireMat.color.set(0xffffff); this.wireMat.opacity = 0.22; }
      else { this.wireMat.color.set(0x0b0e12); this.wireMat.opacity = 0.35; }
      this.wireMat.needsUpdate = true;
    }
    for (const w of this.wireMeshes) w.visible = show;
    // Push filled surfaces back a little so the lines win the depth test instead of flickering through them.
    const mats = new Set();
    for (const mesh of this.origMaterials.keys()) if (!this.insideCollision(mesh)) (Array.isArray(mesh.material) ? mesh.material : [mesh.material]).forEach((m) => mats.add(m));
    mats.forEach((m) => { if (m.polygonOffset !== show) { m.polygonOffset = show; m.polygonOffsetFactor = 1; m.polygonOffsetUnits = 1; m.needsUpdate = true; } });
    this.requestRender();
  }
  set(flag, value) {
    this.flags[flag] = value;
    if (flag === 'wire') this.applyWire();
    else if (flag === 'shading') this.applyShading();
    else if (flag === 'turntable') this.controls.autoRotate = !!value;
    else if (flag === 'collision') { this.applyCollision(); this.buildOverlays(); }
    else this.buildOverlays();
    this.requestRender(); this.onState?.();
  }
  setBackground(name) {
    this.background = name in BACKGROUNDS ? name : 'dark';
    this.canvas.style.background = BACKGROUNDS[this.background]; this.onState?.();
  }
  setLight(patch) { Object.assign(this.light, patch); this.requestRender(); }

  buildOverlays() {
    if (!this.ok) return;
    this.overlays.clear(); this.gridObj = this.groundObj = null; if (!this.root) return;
    this.root.updateMatrixWorld(true);
    const size = Math.ceil(this.radius * 4);
    if (this.flags.grid) {
      const grid = new THREE.Group();
      const g = new THREE.GridHelper(size, size, 0x3a4656, 0x222a34); g.position.set(this.center.x, 0, this.center.z); g.material.transparent = true; g.material.opacity = 0.8; grid.add(g);
      grid.add(new THREE.AxesHelper(Math.max(1, this.radius * 0.35)));
      this.overlays.add(grid); this.gridObj = grid;
    }
    if (this.flags.shadow) {
      const plane = new THREE.Mesh(new THREE.PlaneGeometry(size * 2, size * 2).rotateX(-Math.PI / 2), new THREE.ShadowMaterial({ opacity: 0.32, transparent: true, depthWrite: false }));
      plane.position.set(this.center.x, this.groundY - this.radius * 0.001, this.center.z); plane.receiveShadow = true; plane.renderOrder = -1;
      this.overlays.add(plane); this.groundObj = plane;
    }
    this.key.castShadow = this.flags.shadow;
    if (this.flags.bbox) { const b = this.bounds(); if (!b.isEmpty()) { const h = new THREE.Box3Helper(b, 0xff6a1a); this.overlays.add(h); } }
    if (this.flags.collision && this.collisionGroup) this.addColliderHelpers();
    if (this.flags.rig) this.addRigHelpers();
    this.requestRender();
  }
  addColliderHelpers() {
    const mat = new THREE.LineBasicMaterial({ color: 0x3ddc97, depthTest: false });
    this.collisionGroup.traverse((o) => {
      const c = o.userData?.aro_collider; if (!c || o.isMesh) return;
      const p = o.getWorldPosition(new THREE.Vector3()); let geo = null;
      if (c.kind === 'box' && c.size) geo = new THREE.BoxGeometry(...c.size);
      else if (c.kind === 'sphere' && c.radius) geo = new THREE.SphereGeometry(c.radius, 16, 12);
      else if (c.kind === 'capsule' && c.radius) { geo = new THREE.CapsuleGeometry(c.radius, Math.max(0, (c.height || 2 * c.radius) - 2 * c.radius), 6, 12); if (c.axis === 'X') geo.rotateZ(Math.PI / 2); else if (c.axis === 'Z') geo.rotateX(Math.PI / 2); }
      if (!geo) return;
      const e = new THREE.LineSegments(new THREE.EdgesGeometry(geo, 20), mat); e.position.copy(p); e.renderOrder = 11; this.overlays.add(e);
    });
  }
  addRigHelpers() {
    const len = Math.max(0.25, this.radius * 0.12);
    this.root.traverse((o) => {
      const r = o.userData?.aro_rig; if (!r) return;
      const p = o.getWorldPosition(new THREE.Vector3());
      const color = { wheel_spin: 0xff6a1a, steering: 0x5cb8ff, suspension: 0xffc247, door: 0xff5c6c, mirror: 0xff5c6c, wiper: 0xff5c6c, light: 0xffffaa, attachment: 0xc792ff }[r.role] || 0x9aa7b8;
      const axis = r.axis ? new THREE.Vector3(...r.axis).normalize() : new THREE.Vector3(0, 1, 0);
      const a = new THREE.ArrowHelper(axis, p, r.role === 'light' ? len * 0.8 : len, color, len * 0.28, len * 0.16);
      a.line.material.depthTest = false; a.cone.material.depthTest = false; a.renderOrder = 12; this.overlays.add(a);
    });
  }

  stats() {
    const vis = this.visibleVisuals(); let verts = 0, tris = 0; const mats = new Set(), imgs = new Set(); let uvs = true;
    for (const m of vis) {
      const g = m.geometry; verts += g.attributes.position.count; tris += g.index ? g.index.count / 3 : g.attributes.position.count / 3;
      if (!g.attributes.uv) uvs = false;
      const orig = this.origMaterials.has(m) ? this.origMaterials.get(m) : m.material;
      for (const mt of Array.isArray(orig) ? orig : [orig]) { mats.add(mt.name || mt.uuid); ['map', 'normalMap', 'roughnessMap', 'metalnessMap', 'aoMap', 'emissiveMap'].forEach((k) => mt[k]?.image && imgs.add(mt[k].image)); }
    }
    const b = this.bounds(); const size = b.isEmpty() ? [0, 0, 0] : b.getSize(new THREE.Vector3()).toArray();
    const lods = this.lodLevels.map((lv) => ({ level: lv, triangles: this.lodNodes.get(lv).reduce((s, m) => s + (m.geometry.index ? m.geometry.index.count / 3 : 0), 0) }));
    return { vertices: verts, triangles: Math.round(tris), materials: mats.size, textures: imgs.size, dimensions: size, fileSize: this.fileSize, lod: this.lod, lods, meta: this.meta, uvs: vis.length > 0 && uvs };
  }

  screenshot() { this.renderNow(); return this.canvas.toDataURL('image/png'); }
  dispose() {
    this.disposed = true; cancelAnimationFrame(this.raf); this.ro?.disconnect(); this.controls?.dispose?.(); this.clearModel();
    this.clayTex?.dispose?.(); this.uvTex?.dispose?.();
    this.env?.dispose?.(); this.renderer?.dispose?.(); this.canvas?.remove();
  }
}

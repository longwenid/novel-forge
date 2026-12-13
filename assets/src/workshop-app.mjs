// Novel Forge — 3D Pixel Editorial Office Workshop Dashboard
// Supports: (1) Antigravity MCP App via @modelcontextprotocol/ext-apps,
//           (2) Local Live HTTP Server (/api/state),
//           (3) Standalone Offline HTML Snapshot (window.__WORKSHOP_INITIAL_STATE__).

import {
  ACESFilmicToneMapping,
  AmbientLight,
  BoxGeometry,
  CanvasTexture,
  CatmullRomCurve3,
  Clock,
  Color,
  DirectionalLight,
  Group,
  HemisphereLight,
  MathUtils,
  Mesh,
  MeshBasicMaterial,
  MeshLambertMaterial,
  MeshStandardMaterial,
  NearestFilter,
  PCFSoftShadowMap,
  PerspectiveCamera,
  PointLight,
  Raycaster,
  Scene,
  Sprite,
  SpriteMaterial,
  SRGBColorSpace,
  Vector2,
  Vector3,
  WebGLRenderer,
} from 'three';
import { App } from '@modelcontextprotocol/ext-apps';

const THREE = {
  ACESFilmicToneMapping, AmbientLight, BoxGeometry, CanvasTexture, CatmullRomCurve3,
  Clock, Color, DirectionalLight, Group, HemisphereLight, MathUtils, Mesh,
  MeshBasicMaterial, MeshLambertMaterial, MeshStandardMaterial, NearestFilter,
  PCFSoftShadowMap, PerspectiveCamera, PointLight, Raycaster, Scene, Sprite,
  SpriteMaterial, SRGBColorSpace, Vector2, Vector3, WebGLRenderer,
};

// ---------- Formatting Helpers ----------
function fmtNum(n) {
  const v = Number(n || 0);
  return v.toLocaleString('zh-CN');
}

function fmtCompact(n) {
  const v = Number(n || 0);
  if (v >= 1_000_000) return (v / 1_000_000).toFixed(2) + 'M';
  if (v >= 10_000) return (v / 1_000).toFixed(1) + 'k';
  if (v >= 1_000) return (v / 1_000).toFixed(2) + 'k';
  return String(Math.round(v));
}

function fmtWords(n) {
  const v = Number(n || 0);
  if (v >= 10_000) return (v / 10_000).toFixed(2) + ' 万字';
  return fmtNum(v) + ' 字';
}

function fmtDuration(sec) {
  if (sec === null || sec === undefined || Number.isNaN(Number(sec))) return '—';
  const s = Math.max(0, Math.round(Number(sec)));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  if (h > 0) return `${h}h ${String(m).padStart(2, '0')}m`;
  if (m > 0) return `${m}m ${String(r).padStart(2, '0')}s`;
  return `${r}s`;
}

function escHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

const STATUS_META = {
  done: { label: '已清零', badge: 'ok' },
  warning: { label: '待复核', badge: 'warn' },
  packing: { label: '打包中', badge: 'active' },
  drafting: { label: '写稿中', badge: 'active' },
  gate: { label: '机械门', badge: 'active' },
  reviewing: { label: '审稿中', badge: 'active' },
  revising: { label: '修订中', badge: 'active' },
  pending: { label: '待写', badge: 'muted' },
};

const ACTIVE_STATUSES = new Set(['packing', 'drafting', 'gate', 'reviewing', 'revising']);

// ---------- Cozy Pixel Editorial Office Palettes ----------
const SHELF_THEMES = [
  { name: '琥珀金卷', spineA: '#e2a346', spineB: '#c46f2d', spineC: '#f2d085', badge: '#f0b85c', base: '#3d2817' },
  { name: '海渊蓝卷', spineA: '#4d9de0', spineB: '#2f6ea8', spineC: '#8ad0ff', badge: '#62b6ff', base: '#182b40' },
  { name: '翡翠绿卷', spineA: '#3ec48f', spineB: '#268a64', spineC: '#8ef0c5', badge: '#48d69f', base: '#16362a' },
  { name: '绯红焰卷', spineA: '#e0636f', spineB: '#a83b46', spineC: '#ff9ea8', badge: '#f27280', base: '#3b1920' },
  { name: '紫罗兰卷', spineA: '#9b74e8', spineB: '#6b47b3', spineC: '#cbb3ff', badge: '#b08aff', base: '#271a42' },
  { name: '青瓷釉卷', spineA: '#45c5cc', spineB: '#28868f', spineC: '#98eef2', badge: '#54d8e0', base: '#17363a' },
];

// ---------- Crisp Pixel-Art Procedural Texture Helpers ----------
function makePixelTex(w, h, drawFn) {
  const c = document.createElement('canvas');
  c.width = w;
  c.height = h;
  const ctx = c.getContext('2d');
  ctx.imageSmoothingEnabled = false;
  drawFn(ctx, w, h);
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.magFilter = THREE.NearestFilter;
  tex.minFilter = THREE.NearestFilter;
  tex.generateMipmaps = false;
  tex.needsUpdate = true;
  return tex;
}

function createWoodFloorTex() {
  return makePixelTex(64, 64, (ctx, w, h) => {
    ctx.fillStyle = '#70492e';
    ctx.fillRect(0, 0, w, h);
    const tones = ['#7d5234', '#694329', '#875b3b', '#734b2f'];
    for (let row = 0; row < 8; row++) {
      const y = row * 8;
      const offset = (row % 2) * 16;
      for (let col = -1; col < 3; col++) {
        const x = col * 32 + offset;
        ctx.fillStyle = tones[(row * 3 + col + 4) % tones.length];
        ctx.fillRect(x, y, 31, 7);
        // subtle wood grain pixels
        ctx.fillStyle = 'rgba(255,220,175,0.08)';
        ctx.fillRect(x + 4, y + 2, 10, 1);
        ctx.fillRect(x + 18, y + 5, 8, 1);
        ctx.fillStyle = 'rgba(30,15,6,0.28)';
        ctx.fillRect(x, y + 7, 32, 1);
        ctx.fillRect(x + 31, y, 1, 8);
      }
    }
  });
}

function createRugTex() {
  return makePixelTex(48, 36, (ctx, w, h) => {
    ctx.fillStyle = '#8f3439';
    ctx.fillRect(0, 0, w, h);
    // Warm cream border
    ctx.fillStyle = '#e5cba0';
    ctx.fillRect(2, 2, w - 4, 2);
    ctx.fillRect(2, h - 4, w - 4, 2);
    ctx.fillRect(2, 2, 2, h - 4);
    ctx.fillRect(w - 4, 2, 2, h - 4);
    // Inner gold pixel pattern
    ctx.fillStyle = '#d99848';
    ctx.fillRect(6, 6, w - 12, 1);
    ctx.fillRect(6, h - 7, w - 12, 1);
    ctx.fillRect(6, 6, 1, h - 12);
    ctx.fillRect(w - 7, 6, 1, h - 12);
    // Center diamond motif
    ctx.fillStyle = '#e8c47a';
    const cx = Math.floor(w / 2), cy = Math.floor(h / 2);
    for (let dy = -5; dy <= 5; dy++) {
      const span = 6 - Math.abs(dy);
      ctx.fillRect(cx - span, cy + dy, span * 2, 1);
    }
    ctx.fillStyle = '#78262b';
    for (let dy = -2; dy <= 2; dy++) {
      const span = 3 - Math.abs(dy);
      ctx.fillRect(cx - span, cy + dy, span * 2, 1);
    }
  });
}

function createWallTex() {
  return makePixelTex(64, 48, (ctx, w, h) => {
    // Upper cozy cream-slate plaster
    ctx.fillStyle = '#332d42';
    ctx.fillRect(0, 0, w, h);
    // Subtle vertical wallpaper stripes
    ctx.fillStyle = '#3a334a';
    for (let x = 0; x < w; x += 8) {
      ctx.fillRect(x, 0, 3, h - 14);
    }
    // Wainscoting wood trim at bottom
    ctx.fillStyle = '#573926';
    ctx.fillRect(0, h - 14, w, 14);
    ctx.fillStyle = '#734d34';
    ctx.fillRect(0, h - 15, w, 2);
    for (let x = 2; x < w; x += 12) {
      ctx.fillStyle = '#472d1d';
      ctx.fillRect(x, h - 11, 8, 8);
      ctx.fillStyle = '#63422c';
      ctx.fillRect(x + 1, h - 10, 6, 6);
    }
  });
}

function createWindowNightTex() {
  return makePixelTex(48, 36, (ctx, w, h) => {
    // Deep indigo pixel night sky
    ctx.fillStyle = '#11162e';
    ctx.fillRect(0, 0, w, h);
    ctx.fillStyle = '#192245';
    ctx.fillRect(0, 14, w, 10);
    ctx.fillStyle = '#252f59';
    ctx.fillRect(0, 24, w, 12);

    // Pixel crescent moon
    ctx.fillStyle = '#ffe9a6';
    ctx.fillRect(34, 5, 5, 5);
    ctx.fillRect(33, 6, 7, 3);
    ctx.fillStyle = '#11162e';
    ctx.fillRect(36, 5, 4, 4);

    // Twinkling pixel stars
    const stars = [[6, 5], [14, 9], [22, 4], [28, 11], [10, 15], [42, 13]];
    ctx.fillStyle = '#fff5d6';
    stars.forEach(([x, y]) => ctx.fillRect(x, y, 1, 1));

    // Distant city skyline silhouettes
    ctx.fillStyle = '#0e1326';
    const bldgs = [[2, 20, 7, 16], [10, 16, 8, 20], [19, 22, 6, 14], [26, 18, 9, 18], [36, 21, 10, 15]];
    bldgs.forEach(([x, y, bw, bh]) => ctx.fillRect(x, y, bw, bh));

    // Warm lit apartment windows
    ctx.fillStyle = '#f5c26b';
    const lits = [[4, 23], [6, 26], [12, 19], [15, 22], [12, 26], [28, 21], [31, 24], [39, 24], [42, 27]];
    lits.forEach(([x, y]) => ctx.fillRect(x, y, 2, 2));
  });
}

function createMonitorTex(mode = 'writing') {
  return makePixelTex(32, 22, (ctx, w, h) => {
    ctx.fillStyle = mode === 'writing' ? '#132436' : mode === 'gate' ? '#122922' : '#261b33';
    ctx.fillRect(0, 0, w, h);
    // Header bar
    ctx.fillStyle = mode === 'writing' ? '#2c5a8a' : mode === 'gate' ? '#267d5e' : '#6c4496';
    ctx.fillRect(0, 0, w, 3);
    // Pixel text lines
    const cols = mode === 'writing'
      ? ['#7cd4ff', '#f5d27a', '#b6d8f2', '#6ee8b8']
      : mode === 'gate'
        ? ['#5ce8a9', '#f5d27a', '#9de8c8', '#5ce8a9']
        : ['#e3b8ff', '#ffd18c', '#c8b8e8', '#8ad0ff'];
    for (let row = 0; row < 6; row++) {
      ctx.fillStyle = cols[row % cols.length];
      const len = 8 + ((row * 7) % 18);
      ctx.fillRect(2, 5 + row * 2.5, len, 1.5);
    }
    // Blinking cursor pixel
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(22, 17, 2, 2);
  });
}

function createCorkboardTex() {
  return makePixelTex(48, 28, (ctx, w, h) => {
    ctx.fillStyle = '#9c6c42';
    ctx.fillRect(0, 0, w, h);
    // Frame
    ctx.strokeStyle = '#54351e';
    ctx.lineWidth = 2;
    ctx.strokeRect(1, 1, w - 2, h - 2);
    // Colorful sticky notes
    const notes = [
      [4, 4, 8, 7, '#f7e074'],
      [14, 5, 9, 8, '#8ad8ff'],
      [25, 4, 8, 7, '#ff9aa8'],
      [35, 5, 8, 8, '#8ef0c0'],
      [6, 14, 10, 8, '#ffd08a'],
      [19, 15, 9, 7, '#f7e074'],
      [31, 15, 11, 8, '#c5a8ff'],
    ];
    notes.forEach(([x, y, nw, nh, col]) => {
      ctx.fillStyle = col;
      ctx.fillRect(x, y, nw, nh);
      ctx.fillStyle = '#d94848';
      ctx.fillRect(x + Math.floor(nw / 2), y, 1, 1);
      ctx.fillStyle = 'rgba(40,30,20,0.4)';
      ctx.fillRect(x + 1, y + 3, nw - 3, 1);
      ctx.fillRect(x + 1, y + 5, nw - 4, 1);
    });
  });
}

function createPixelBubbleSprite(title, sub, borderHex = '#f0b85c', bgHex = 'rgba(20, 17, 30, 0.90)') {
  const w = 256;
  const h = 68;
  const c = document.createElement('canvas');
  c.width = w;
  c.height = h;
  const ctx = c.getContext('2d');
  ctx.clearRect(0, 0, w, h);

  // Crisp pixel-box bubble with stepped corners
  ctx.fillStyle = bgHex;
  ctx.fillRect(6, 4, w - 12, h - 14);
  ctx.fillRect(2, 8, w - 4, h - 22);

  // Pixel border
  ctx.fillStyle = borderHex;
  ctx.fillRect(6, 2, w - 12, 3);
  ctx.fillRect(6, h - 12, w - 12, 3);
  ctx.fillRect(2, 6, 3, h - 20);
  ctx.fillRect(w - 5, 6, 3, h - 20);
  // Little bottom pointer pixel
  ctx.fillRect(w / 2 - 5, h - 9, 10, 3);
  ctx.fillRect(w / 2 - 2, h - 6, 4, 3);

  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.font = '700 20px "PingFang SC", "Microsoft YaHei UI", sans-serif';
  ctx.fillStyle = '#fff5e0';
  ctx.fillText(String(title || '').slice(0, 11), w / 2, 22);

  if (sub) {
    ctx.font = '600 14px "JetBrains Mono", "Microsoft YaHei UI", monospace';
    ctx.fillStyle = borderHex;
    ctx.fillText(String(sub).slice(0, 16), w / 2, 43);
  }

  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.needsUpdate = true;
  const mat = new THREE.SpriteMaterial({ map: tex, transparent: true, depthWrite: false });
  const sp = new THREE.Sprite(mat);
  sp.scale.set(2.25, 0.6, 1);
  return sp;
}

function createSignBoardTex(title) {
  const w = 320;
  const h = 56;
  const c = document.createElement('canvas');
  c.width = w;
  c.height = h;
  const ctx = c.getContext('2d');
  ctx.fillStyle = '#291c14';
  ctx.fillRect(0, 0, w, h);
  ctx.strokeStyle = '#d9a14a';
  ctx.lineWidth = 4;
  ctx.strokeRect(3, 3, w - 6, h - 6);
  ctx.fillStyle = '#f5d284';
  ctx.font = '700 22px "PingFang SC", "Microsoft YaHei UI", sans-serif';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  const txt = `✦ ${String(title || '像素编辑部').slice(0, 12)} · 编辑部 ✦`;
  ctx.fillText(txt, w / 2, h / 2 + 1);
  const tex = new THREE.CanvasTexture(c);
  tex.colorSpace = THREE.SRGBColorSpace;
  tex.needsUpdate = true;
  return tex;
}

// Helper: build a voxel box mesh with shadow support
function vox(w, h, d, colorOrMat, x = 0, y = 0, z = 0, castShadow = true, receiveShadow = true) {
  const geo = new THREE.BoxGeometry(w, h, d);
  const mat = (typeof colorOrMat === 'number' || typeof colorOrMat === 'string')
    ? new THREE.MeshLambertMaterial({ color: colorOrMat })
    : colorOrMat;
  const m = new THREE.Mesh(geo, mat);
  m.position.set(x, y, z);
  m.castShadow = castShadow;
  m.receiveShadow = receiveShadow;
  return m;
}

// Helper: build a charming voxel pixel character (sitting or standing)
function buildPixelCharacter(opts) {
  const {
    shirt = 0x4a82c4,
    pants = 0x2c3447,
    hair = 0x241c1a,
    skin = 0xf5cfa8,
    glasses = true,
    accent = 0xf0b85c,
    sitting = true,
  } = opts || {};

  const g = new THREE.Group();
  const yOff = sitting ? 0.36 : 0.45;

  // Torso
  const torso = vox(0.46, 0.50, 0.28, shirt, 0, yOff + 0.25, 0);
  g.add(torso);
  // Collar / tie / scarf accent
  g.add(vox(0.16, 0.14, 0.30, accent, 0, yOff + 0.40, 0.01));

  // Head group (can bob/nod)
  const headGroup = new THREE.Group();
  headGroup.position.set(0, yOff + 0.52, 0);
  headGroup.add(vox(0.46, 0.44, 0.44, skin, 0, 0.22, 0));
  // Hair cap
  headGroup.add(vox(0.50, 0.16, 0.48, hair, 0, 0.42, -0.01));
  headGroup.add(vox(0.50, 0.28, 0.14, hair, 0, 0.24, -0.18));
  headGroup.add(vox(0.10, 0.16, 0.16, hair, -0.22, 0.32, 0.06));
  headGroup.add(vox(0.10, 0.16, 0.16, hair, 0.22, 0.32, 0.06));
  // Eyes
  headGroup.add(vox(0.06, 0.07, 0.04, 0x1b1924, -0.10, 0.22, 0.22, false, false));
  headGroup.add(vox(0.06, 0.07, 0.04, 0x1b1924, 0.10, 0.22, 0.22, false, false));
  // Blush cheeks
  headGroup.add(vox(0.06, 0.04, 0.03, 0xf29b9b, -0.16, 0.15, 0.22, false, false));
  headGroup.add(vox(0.06, 0.04, 0.03, 0xf29b9b, 0.16, 0.15, 0.22, false, false));
  if (glasses) {
    headGroup.add(vox(0.14, 0.11, 0.03, 0x302b38, -0.10, 0.22, 0.23, false, false));
    headGroup.add(vox(0.14, 0.11, 0.03, 0x302b38, 0.10, 0.22, 0.23, false, false));
    headGroup.add(vox(0.08, 0.03, 0.03, 0x302b38, 0, 0.23, 0.23, false, false));
    // Lens glint
    headGroup.add(vox(0.09, 0.07, 0.035, 0x99d9ff, -0.10, 0.22, 0.232, false, false));
    headGroup.add(vox(0.09, 0.07, 0.035, 0x99d9ff, 0.10, 0.22, 0.232, false, false));
  }
  g.add(headGroup);

  // Arms (pivoted at shoulder for typing/writing animation)
  const leftArm = new THREE.Group();
  leftArm.position.set(-0.30, yOff + 0.42, 0.02);
  leftArm.add(vox(0.14, 0.34, 0.14, shirt, 0, -0.12, 0.06));
  leftArm.add(vox(0.12, 0.10, 0.12, skin, 0, -0.28, 0.12));
  leftArm.rotation.x = sitting ? -0.95 : -0.15;
  g.add(leftArm);

  const rightArm = new THREE.Group();
  rightArm.position.set(0.30, yOff + 0.42, 0.02);
  rightArm.add(vox(0.14, 0.34, 0.14, shirt, 0, -0.12, 0.06));
  rightArm.add(vox(0.12, 0.10, 0.12, skin, 0, -0.28, 0.12));
  rightArm.rotation.x = sitting ? -0.95 : -0.15;
  g.add(rightArm);

  // Legs
  if (sitting) {
    g.add(vox(0.18, 0.16, 0.36, pants, -0.12, yOff - 0.04, 0.12));
    g.add(vox(0.18, 0.16, 0.36, pants, 0.12, yOff - 0.04, 0.12));
    g.add(vox(0.16, 0.28, 0.16, pants, -0.12, yOff - 0.20, 0.24));
    g.add(vox(0.16, 0.28, 0.16, pants, 0.12, yOff - 0.20, 0.24));
  } else {
    g.add(vox(0.18, 0.45, 0.18, pants, -0.12, 0.22, 0));
    g.add(vox(0.18, 0.45, 0.18, pants, 0.12, 0.22, 0));
  }

  return { group: g, headGroup, leftArm, rightArm };
}

// Helper: build a cozy voxel office chair
function buildOfficeChair(color = 0x3b4254) {
  const g = new THREE.Group();
  g.add(vox(0.56, 0.08, 0.56, color, 0, 0.36, 0));
  g.add(vox(0.54, 0.54, 0.09, color, 0, 0.64, -0.24));
  g.add(vox(0.10, 0.32, 0.10, 0x222630, 0, 0.18, 0));
  g.add(vox(0.52, 0.05, 0.10, 0x222630, 0, 0.04, 0));
  g.add(vox(0.10, 0.05, 0.52, 0x222630, 0, 0.04, 0));
  return g;
}

// ---------- Three.js Pixel Editorial Office Stage ----------
class PixelOfficeStage {
  constructor(container, onHover, onSelect) {
    this.container = container;
    this.onHover = onHover;
    this.onSelect = onSelect;
    this.theme = 'dark';
    this.autoOrbit = true;
    this.state = null;
    this.webglOk = true;
    this.disposed = false;

    // Cozy isometric cutaway camera view
    this.baseTheta = 0.62;
    this.sph = { theta: 0.62, phi: 0.96, radius: 14.8 };
    this.targetSph = { theta: 0.62, phi: 0.96, radius: 14.8 };
    this.lookAt = new THREE.Vector3(0, 0.9, 0.2);
    this.targetLookAt = new THREE.Vector3(0, 0.9, 0.2);
    this.dragging = false;
    this.dragMoved = false;
    this.lastPtr = { x: 0, y: 0 };

    this.pickables = [];
    this.shelfEntries = []; // { volume, group, hitbox, pos, badge, glowLight }
    this.shelfByVol = new Map();
    this.stationMap = new Map(); // packing | drafting | gate | reviewing
    this.selectedVol = null;
    this.hoveredMesh = null;
    this.steamParticles = [];
    this.packetMeshes = [];
    this.packetCurve = null;
    this.signMesh = null;

    this.clock = new THREE.Clock();
    this.raycaster = new THREE.Raycaster();
    this.pointer = new THREE.Vector2(-9, -9);
    this._tmpScale = new THREE.Vector3();
    this.dagAffectedVols = new Set();
    this.dagSafeVols = new Set();

    this._init();
  }

  _init() {
    const w = Math.max(200, this.container.clientWidth || 640);
    const h = Math.max(200, this.container.clientHeight || 420);

    try {
      this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false, powerPreference: 'high-performance' });
      this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
      this.renderer.setSize(w, h);
      this.renderer.shadowMap.enabled = true;
      this.renderer.shadowMap.type = THREE.PCFSoftShadowMap;
      this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
      this.renderer.toneMappingExposure = 1.08;
      this.container.innerHTML = '';
      this.container.appendChild(this.renderer.domElement);
    } catch (_) {
      this.webglOk = false;
      this._initFallback2D();
      return;
    }

    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color(0x161321);
    this.camera = new THREE.PerspectiveCamera(34, w / h, 0.2, 120);

    // Warm cozy studio lighting (warm indoor lamps + subtle cool night moon rim)
    const hemi = new THREE.HemisphereLight(0xffe7c2, 0x262038, 0.78);
    this.scene.add(hemi);

    const dirLight = new THREE.DirectionalLight(0xfff0d4, 1.35);
    dirLight.position.set(8.5, 13, 9.5);
    dirLight.castShadow = true;
    dirLight.shadow.mapSize.set(1024, 1024);
    dirLight.shadow.camera.near = 2;
    dirLight.shadow.camera.far = 36;
    const d = 10;
    dirLight.shadow.camera.left = -d;
    dirLight.shadow.camera.right = d;
    dirLight.shadow.camera.top = d;
    dirLight.shadow.camera.bottom = -d;
    dirLight.shadow.bias = -0.0008;
    this.scene.add(dirLight);

    // Cool moonlight rim from the left window
    const moonLight = new THREE.DirectionalLight(0x6fa8ff, 0.42);
    moonLight.position.set(-10, 6, -2);
    this.scene.add(moonLight);

    // Build static cozy cutaway editorial room & stations
    this._buildRoomShell();
    this._buildStations();
    this._buildDecor();

    // Dynamic group for volume bookshelves, status bubbles, flying paper packets
    this.dynamicGroup = new THREE.Group();
    this.scene.add(this.dynamicGroup);

    this._bindEvents();
    this._animate();
  }

  _buildRoomShell() {
    const room = new THREE.Group();
    this.scene.add(room);

    // Thick diorama wood plinth base
    const base = vox(11.6, 0.56, 9.6, 0x2b1d15, 0, -0.28, 0, false, true);
    base.userData = { kind: 'room' };
    room.add(base);
    this.roomFloorHitbox = base;

    // Warm pixel wood floor tiles
    const floorTex = createWoodFloorTex();
    floorTex.repeat.set(3, 2.5);
    const floorMat = new THREE.MeshLambertMaterial({ map: floorTex });
    const floor = vox(11.2, 0.08, 9.2, floorMat, 0, 0.04, 0, false, true);
    floor.userData = { kind: 'room' };
    room.add(floor);
    this.floorMesh = floor;

    // Cozy woven pixel rug in center
    const rugTex = createRugTex();
    const rug = vox(5.2, 0.04, 3.8, new THREE.MeshLambertMaterial({ map: rugTex }), -0.2, 0.09, 0.5, false, true);
    rug.userData = { kind: 'room' };
    room.add(rug);

    // Back wall (-Z) & Left wall (-X) cutaway shell
    const wallTex = createWallTex();
    const wallMat = new THREE.MeshLambertMaterial({ map: wallTex });
    // Back wall
    room.add(vox(11.4, 4.1, 0.34, wallMat, 0, 2.05, -4.6, true, true));
    // Back wall top cap
    room.add(vox(11.6, 0.14, 0.44, 0x452d1f, 0, 4.14, -4.6, false, true));
    // Left wall
    room.add(vox(0.34, 4.1, 9.4, wallMat, -5.6, 2.05, 0, true, true));
    // Left wall top cap
    room.add(vox(0.44, 0.14, 9.6, 0x452d1f, -5.6, 4.14, 0, false, true));

    // Large Pixel Night Window on Left Wall
    const winGroup = new THREE.Group();
    winGroup.position.set(-5.40, 2.35, 0.4);
    winGroup.add(vox(0.14, 2.05, 2.85, 0x4f3422, 0, 0, 0)); // frame
    const winTex = createWindowNightTex();
    winGroup.add(vox(0.08, 1.80, 2.60, new THREE.MeshBasicMaterial({ map: winTex }), 0.05, 0, 0, false, false));
    // Window crossbars
    winGroup.add(vox(0.10, 1.82, 0.08, 0x5c3d28, 0.08, 0, 0));
    winGroup.add(vox(0.10, 0.08, 2.62, 0x5c3d28, 0.08, 0.1, 0));
    // Window sill
    winGroup.add(vox(0.30, 0.10, 3.0, 0x6b472f, 0.08, -1.02, 0));
    room.add(winGroup);

    // Corkboard with sticky notes on left wall near front
    const corkTex = createCorkboardTex();
    room.add(vox(0.10, 1.2, 1.9, new THREE.MeshLambertMaterial({ map: corkTex }), -5.40, 2.25, 3.1, false, false));

    // Editorial Office Hanging Signboard on back wall top
    const signTex = createSignBoardTex('Novel Forge');
    this.signMesh = vox(3.8, 0.66, 0.10, new THREE.MeshBasicMaterial({ map: signTex }), 0, 3.55, -4.38, false, false);
    this.signMesh.userData = { kind: 'room' };
    room.add(this.signMesh);
  }

  _buildStations() {
    // =========================================================================
    // 1. PACKING STATION (档案资料打包台 · 0-Token Python) — Left-Back (-3.8, 0, -2.5)
    // =========================================================================
    const packGroup = new THREE.Group();
    packGroup.position.set(-3.8, 0.08, -2.1);
    this.scene.add(packGroup);

    // Vintage Filing Cabinet
    packGroup.add(vox(1.1, 1.7, 0.9, 0x445863, -0.45, 0.85, -0.25));
    for (let i = 0; i < 3; i++) {
      packGroup.add(vox(0.92, 0.42, 0.06, 0x566f7d, -0.45, 0.34 + i * 0.50, 0.21));
      packGroup.add(vox(0.24, 0.06, 0.08, 0xd4a44a, -0.45, 0.36 + i * 0.50, 0.25));
    }
    // Packing Table + Paper Stack
    packGroup.add(vox(1.2, 0.10, 0.9, 0x9c6e44, 0.65, 0.84, 0.05));
    packGroup.add(vox(0.10, 0.84, 0.10, 0x5e4028, 0.12, 0.42, -0.34));
    packGroup.add(vox(0.10, 0.84, 0.10, 0x5e4028, 1.18, 0.42, -0.34));
    packGroup.add(vox(0.10, 0.84, 0.10, 0x5e4028, 0.12, 0.42, 0.42));
    packGroup.add(vox(0.10, 0.84, 0.10, 0x5e4028, 1.18, 0.42, 0.42));
    // Crisp manuscript stacks
    packGroup.add(vox(0.42, 0.18, 0.54, 0xf2ebd9, 0.45, 0.98, 0.05));
    packGroup.add(vox(0.42, 0.06, 0.54, 0x3ad098, 0.45, 1.08, 0.05)); // green ribbon
    // Status beacon
    const packBeacon = vox(0.24, 0.24, 0.24, new THREE.MeshBasicMaterial({ color: 0x3ad098 }), -0.45, 1.84, -0.25, false, false);
    packGroup.add(packBeacon);
    const packLight = new THREE.PointLight(0x3ad098, 0.5, 4.5);
    packLight.position.set(0.2, 1.9, 0.1);
    packGroup.add(packLight);

    const packHit = vox(2.3, 2.1, 1.4, new THREE.MeshBasicMaterial({ visible: false }), 0.1, 1.0, 0, false, false);
    packHit.userData = { kind: 'station', stationId: 'packing', label: '资料打包台', role: '0-Token Python 引擎', desc: '按需组装 SHA-256 缓存章包，零 Token 消耗' };
    packGroup.add(packHit);

    this.stationMap.set('packing', {
      group: packGroup,
      hitbox: packHit,
      beacon: packBeacon,
      light: packLight,
      pos: new THREE.Vector3(-3.6, 1.1, -2.0),
      bubbleAnchor: new THREE.Vector3(-3.6, 2.55, -2.0),
    });

    // =========================================================================
    // 2. WRITER DESK (主笔写手工位 · 主模型) — Center-Left (-1.6, 0, 1.1)
    // =========================================================================
    const writerGroup = new THREE.Group();
    writerGroup.position.set(-1.7, 0.08, 1.15);
    this.scene.add(writerGroup);

    // Warm oak desk
    writerGroup.add(vox(2.2, 0.12, 1.15, 0xa87546, 0, 0.88, -0.1));
    writerGroup.add(vox(0.12, 0.88, 1.05, 0x6b472b, -1.0, 0.44, -0.1));
    writerGroup.add(vox(0.46, 0.88, 1.05, 0x6b472b, 0.82, 0.44, -0.1)); // drawer pedestal
    writerGroup.add(vox(0.36, 0.20, 0.06, 0x855a38, 0.82, 0.66, 0.44));
    writerGroup.add(vox(0.36, 0.20, 0.06, 0x855a38, 0.82, 0.40, 0.44));

    // Retro CRT/Pixel Monitor facing writer
    const monTex = createMonitorTex('writing');
    writerGroup.add(vox(0.84, 0.62, 0.14, 0x2d3342, -0.1, 1.32, -0.32));
    const writerScreen = vox(0.74, 0.50, 0.04, new THREE.MeshBasicMaterial({ map: monTex }), -0.1, 1.32, -0.24, false, false);
    writerGroup.add(writerScreen);
    writerGroup.add(vox(0.16, 0.16, 0.12, 0x222630, -0.1, 0.98, -0.32));
    writerGroup.add(vox(0.40, 0.05, 0.24, 0x222630, -0.1, 0.94, -0.30));

    // Pixel Mechanical Keyboard & Mouse
    writerGroup.add(vox(0.62, 0.05, 0.22, 0xe8e2d5, -0.1, 0.96, 0.10));
    writerGroup.add(vox(0.12, 0.04, 0.16, 0xe8e2d5, 0.34, 0.96, 0.12));

    // Warm Goose-neck Desk Lamp
    writerGroup.add(vox(0.22, 0.06, 0.22, 0x2a2d38, -0.82, 0.96, -0.35));
    writerGroup.add(vox(0.06, 0.56, 0.06, 0xd4a44a, -0.82, 1.24, -0.35));
    writerGroup.add(vox(0.30, 0.16, 0.22, 0xe8a738, -0.72, 1.54, -0.28));
    const writerLampLight = new THREE.PointLight(0xffbe5c, 2.2, 6.2);
    writerLampLight.position.set(-0.65, 1.55, -0.15);
    writerGroup.add(writerLampLight);

    // Coffee Mug with pixel steam!
    writerGroup.add(vox(0.14, 0.16, 0.14, 0xf2f0eb, 0.65, 1.02, 0.12));
    writerGroup.add(vox(0.10, 0.02, 0.10, 0x4a2a16, 0.65, 1.10, 0.12, false, false));
    for (let i = 0; i < 4; i++) {
      const sp = vox(0.06, 0.06, 0.06, new THREE.MeshBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.55 }), 0.65, 1.18 + i * 0.14, 0.12, false, false);
      sp.userData = { baseY: 1.16, phase: i * 1.55 };
      writerGroup.add(sp);
      this.steamParticles.push(sp);
    }

    // Office Chair + Pixel Writer Character (facing -Z toward monitor)
    const wChair = buildOfficeChair(0x3a4866);
    wChair.position.set(-0.1, 0, 0.72);
    wChair.rotation.y = Math.PI;
    writerGroup.add(wChair);

    const writerChar = buildPixelCharacter({
      shirt: 0x3b7dd8,
      pants: 0x252d3d,
      hair: 0x2b1d17,
      accent: 0xf5c056,
      glasses: true,
      sitting: true,
    });
    writerChar.group.position.set(-0.1, 0.02, 0.68);
    writerChar.group.rotation.y = Math.PI;
    writerGroup.add(writerChar.group);

    const writerHit = vox(2.4, 2.0, 1.9, new THREE.MeshBasicMaterial({ visible: false }), 0, 1.0, 0.15, false, false);
    writerHit.userData = { kind: 'station', stationId: 'drafting', label: '主笔写手工位', role: '主模型执笔', desc: '依据按需章包撰写正文，完成后交由机械门校验' };
    writerGroup.add(writerHit);

    this.stationMap.set('drafting', {
      group: writerGroup,
      hitbox: writerHit,
      char: writerChar,
      screen: writerScreen,
      light: writerLampLight,
      pos: new THREE.Vector3(-1.7, 1.25, 1.1),
      bubbleAnchor: new THREE.Vector3(-1.7, 2.55, 1.1),
    });

    // =========================================================================
    // 3. MECHANICAL QC GATE (机械门质检台 · 0-Token) — Center-Right (1.6, 0, -0.3)
    // =========================================================================
    const gateGroup = new THREE.Group();
    gateGroup.position.set(1.55, 0.08, -0.35);
    this.scene.add(gateGroup);

    // Conveyor Base
    gateGroup.add(vox(1.8, 0.78, 0.92, 0x363d4d, 0, 0.39, 0));
    gateGroup.add(vox(1.74, 0.06, 0.76, 0x222630, 0, 0.80, 0));
    // Arch Gate Frame
    gateGroup.add(vox(0.22, 1.15, 0.96, 0x505b70, -0.32, 1.36, 0));
    gateGroup.add(vox(0.22, 1.15, 0.96, 0x505b70, 0.32, 1.36, 0));
    gateGroup.add(vox(0.92, 0.26, 1.02, 0x505b70, 0, 1.88, 0));
    // Moving Stamp Press Piston
    const stampArm = new THREE.Group();
    stampArm.position.set(0, 1.64, 0);
    stampArm.add(vox(0.14, 0.42, 0.14, 0xd4a44a, 0, -0.15, 0));
    stampArm.add(vox(0.42, 0.12, 0.42, 0x3ad098, 0, -0.38, 0));
    gateGroup.add(stampArm);
    // Manuscript under stamp
    gateGroup.add(vox(0.48, 0.06, 0.56, 0xf7f2e4, 0, 0.86, 0));
    // Signal Beacon on top
    const gateBeacon = vox(0.24, 0.24, 0.24, new THREE.MeshBasicMaterial({ color: 0x3ad098 }), 0, 2.12, 0, false, false);
    gateGroup.add(gateBeacon);
    const gateLight = new THREE.PointLight(0x3ad098, 0.7, 4.5);
    gateLight.position.set(0, 2.2, 0.2);
    gateGroup.add(gateLight);

    const gateHit = vox(2.0, 2.3, 1.2, new THREE.MeshBasicMaterial({ visible: false }), 0, 1.1, 0, false, false);
    gateHit.userData = { kind: 'station', stationId: 'gate', label: '机械门质检台', role: '0-Token 确定性门', desc: '毫秒级检验字数、禁用词、章尾钩子与格式合规' };
    gateGroup.add(gateHit);

    this.stationMap.set('gate', {
      group: gateGroup,
      hitbox: gateHit,
      stampArm,
      beacon: gateBeacon,
      light: gateLight,
      pos: new THREE.Vector3(1.55, 1.2, -0.35),
      bubbleAnchor: new THREE.Vector3(1.55, 2.85, -0.35),
    });

    // =========================================================================
    // 4. REVIEWER / CHIEF EDITOR DESK (独立审稿台 · Flash) — Front-Right (2.6, 0, 2.2)
    // =========================================================================
    const revGroup = new THREE.Group();
    revGroup.position.set(2.55, 0.08, 2.15);
    this.scene.add(revGroup);

    // Executive Dark Walnut Desk
    revGroup.add(vox(2.1, 0.12, 1.1, 0x7a4c30, 0, 0.88, 0));
    revGroup.add(vox(0.42, 0.88, 1.0, 0x52321e, -0.80, 0.44, 0));
    revGroup.add(vox(0.42, 0.88, 1.0, 0x52321e, 0.80, 0.44, 0));
    // Banker's Green Lamp
    revGroup.add(vox(0.18, 0.06, 0.18, 0xd4a44a, 0.68, 0.96, -0.28));
    revGroup.add(vox(0.06, 0.42, 0.06, 0xd4a44a, 0.68, 1.18, -0.28));
    revGroup.add(vox(0.32, 0.14, 0.20, 0x269e6a, 0.68, 1.42, -0.28));
    const revLight = new THREE.PointLight(0x8ff5c6, 1.2, 5.2);
    revLight.position.set(0.65, 1.45, -0.1);
    revGroup.add(revLight);

    // Compact Review Display + Red-Pen Manuscript
    const revTex = createMonitorTex('review');
    revGroup.add(vox(0.64, 0.48, 0.10, 0x2d3342, -0.52, 1.22, -0.28));
    revGroup.add(vox(0.56, 0.38, 0.04, new THREE.MeshBasicMaterial({ map: revTex }), -0.52, 1.22, -0.22, false, false));
    revGroup.add(vox(0.46, 0.06, 0.56, 0xf7f2e4, 0.10, 0.96, 0.08));
    revGroup.add(vox(0.28, 0.04, 0.04, 0xe84a5f, 0.14, 1.00, 0.12)); // red pen

    // Chief Editor Chair & Pixel Character (facing -Z)
    const rChair = buildOfficeChair(0x6e3239);
    rChair.position.set(0.05, 0, 0.72);
    rChair.rotation.y = Math.PI;
    revGroup.add(rChair);

    const revChar = buildPixelCharacter({
      shirt: 0x7d3a46,
      pants: 0x26232e,
      hair: 0x453b4a,
      accent: 0xe6c068,
      glasses: true,
      sitting: true,
    });
    revChar.group.position.set(0.05, 0.02, 0.68);
    revChar.group.rotation.y = Math.PI;
    revGroup.add(revChar.group);

    const revHit = vox(2.3, 2.0, 1.8, new THREE.MeshBasicMaterial({ visible: false }), 0, 1.0, 0.2, false, false);
    revHit.userData = { kind: 'station', stationId: 'reviewing', label: '独立审稿主编台', role: 'Flash 独立审稿', desc: '仅读精简审稿包，检查剧情连贯与节奏并出具裁决' };
    revGroup.add(revHit);

    this.stationMap.set('reviewing', {
      group: revGroup,
      hitbox: revHit,
      char: revChar,
      light: revLight,
      pos: new THREE.Vector3(2.55, 1.25, 2.15),
      bubbleAnchor: new THREE.Vector3(2.55, 2.55, 2.15),
    });
  }

  _buildDecor() {
    const decor = new THREE.Group();
    this.scene.add(decor);

    // Corner Pixel Plant (Front-Left)
    const pot = new THREE.Group();
    pot.position.set(-4.65, 0.08, 3.65);
    pot.add(vox(0.56, 0.52, 0.56, 0xb85d3b, 0, 0.26, 0));
    pot.add(vox(0.64, 0.12, 0.64, 0xc96b47, 0, 0.54, 0));
    pot.add(vox(0.46, 0.06, 0.46, 0x3b2618, 0, 0.58, 0));
    // Voxel leaves
    pot.add(vox(0.12, 0.72, 0.12, 0x2d7a4c, 0, 0.92, 0));
    pot.add(vox(0.52, 0.14, 0.26, 0x3fa364, 0.20, 1.10, 0.10));
    pot.add(vox(0.48, 0.14, 0.26, 0x369158, -0.22, 1.22, -0.06));
    pot.add(vox(0.28, 0.14, 0.48, 0x4bc277, 0.04, 1.34, 0.18));
    pot.add(vox(0.26, 0.14, 0.44, 0x2e824f, -0.06, 1.00, -0.22));
    decor.add(pot);

    // Small Coffee Bar / Side Table (Right-Back corner)
    const bar = new THREE.Group();
    bar.position.set(4.55, 0.08, -1.6);
    bar.add(vox(0.9, 0.88, 1.1, 0x5c3c26, 0, 0.44, 0));
    bar.add(vox(0.96, 0.08, 1.16, 0x855939, 0, 0.90, 0));
    // Pixel Espresso Machine
    bar.add(vox(0.44, 0.46, 0.42, 0xc44b4b, 0.05, 1.17, -0.22));
    bar.add(vox(0.32, 0.16, 0.14, 0x252830, 0.05, 1.26, 0.02));
    bar.add(vox(0.12, 0.14, 0.12, 0xf2f0eb, 0.05, 1.02, 0.06)); // cup
    // Stack of reference books
    bar.add(vox(0.34, 0.09, 0.42, 0x4d9de0, -0.10, 0.98, 0.30));
    bar.add(vox(0.30, 0.08, 0.38, 0xe2a346, -0.08, 1.06, 0.30));
    decor.add(bar);

    // Wall Clock on Back Wall (Left side)
    const clk = new THREE.Group();
    clk.position.set(-4.35, 3.25, -4.38);
    clk.add(vox(0.68, 0.68, 0.10, 0x5e3c24, 0, 0, 0));
    clk.add(vox(0.54, 0.54, 0.12, 0xf5ecd8, 0, 0, 0.02, false, false));
    clk.add(vox(0.05, 0.18, 0.14, 0x222029, 0, 0.07, 0.03, false, false));
    clk.add(vox(0.14, 0.04, 0.14, 0xd44848, 0.06, 0, 0.03, false, false));
    decor.add(clk);
  }

  _initFallback2D() {
    this.container.innerHTML = '<canvas class="fallback-canvas" style="width:100%;height:100%;display:block"></canvas>';
    this.fallbackCanvas = this.container.querySelector('canvas');
    this._drawFallback2D();
  }

  _drawFallback2D() {
    if (!this.fallbackCanvas) return;
    const c = this.fallbackCanvas;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = this.container.clientWidth || 600;
    const h = this.container.clientHeight || 360;
    c.width = w * dpr;
    c.height = h * dpr;
    const ctx = c.getContext('2d');
    ctx.scale(dpr, dpr);
    ctx.fillStyle = '#161321';
    ctx.fillRect(0, 0, w, h);
    ctx.fillStyle = '#f0b85c';
    ctx.font = '700 16px sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText('Novel Forge · 像素编辑部（2D 兼容视图）', w / 2, 36);
    const vols = (this.state && this.state.volumes) || [];
    const cols = Math.max(1, vols.length);
    const sw = Math.min(110, (w - 80) / cols - 12);
    vols.forEach((v, i) => {
      const x = (w - cols * (sw + 12)) / 2 + i * (sw + 12);
      const y = h * 0.28;
      const sh = h * 0.45;
      ctx.fillStyle = '#5c3c26';
      ctx.fillRect(x, y, sw, sh);
      const pct = v.planned ? Math.min(1, v.completed / v.planned) : 0;
      ctx.fillStyle = SHELF_THEMES[i % SHELF_THEMES.length].badge;
      ctx.fillRect(x + 6, y + sh - 6 - (sh - 12) * pct, sw - 12, (sh - 12) * pct);
      ctx.fillStyle = '#fff5e0';
      ctx.font = '600 12px sans-serif';
      ctx.fillText(v.label || `第${v.volume}卷`, x + sw / 2, y + sh + 18);
    });
  }

  _bindEvents() {
    const dom = this.renderer.domElement;

    dom.addEventListener('pointerdown', (e) => {
      this.dragging = true;
      this.dragMoved = false;
      this.lastPtr = { x: e.clientX, y: e.clientY };
      dom.setPointerCapture(e.pointerId);
    });

    dom.addEventListener('pointermove', (e) => {
      const rect = dom.getBoundingClientRect();
      this.pointer.x = ((e.clientX - rect.left) / rect.width) * 2 - 1;
      this.pointer.y = -((e.clientY - rect.top) / rect.height) * 2 + 1;

      if (this.dragging) {
        const dx = e.clientX - this.lastPtr.x;
        const dy = e.clientY - this.lastPtr.y;
        if (Math.abs(dx) + Math.abs(dy) > 3) this.dragMoved = true;
        this.lastPtr = { x: e.clientX, y: e.clientY };
        this.baseTheta = THREE.MathUtils.clamp(this.baseTheta - dx * 0.0065, -0.35, 1.55);
        this.targetSph.theta = this.baseTheta;
        this.targetSph.phi = THREE.MathUtils.clamp(this.targetSph.phi - dy * 0.0055, 0.42, 1.32);
        return;
      }

      this._pickHover(e.clientX, e.clientY);
    });

    dom.addEventListener('pointerup', (e) => {
      if (this.dragging && !this.dragMoved) {
        this._pickClick();
      }
      this.dragging = false;
      try { dom.releasePointerCapture(e.pointerId); } catch (_) {}
    });

    dom.addEventListener('pointerleave', () => {
      this.dragging = false;
      this.hoveredMesh = null;
      if (this.onHover) this.onHover(null, 0, 0);
    });

    dom.addEventListener('wheel', (e) => {
      e.preventDefault();
      this.targetSph.radius = THREE.MathUtils.clamp(this.targetSph.radius + e.deltaY * 0.0085, 5.2, 24);
    }, { passive: false });

    dom.addEventListener('dblclick', () => this.focusActive());

    this._ro = new ResizeObserver(() => this.resize());
    this._ro.observe(this.container);
  }

  resize() {
    if (!this.webglOk) {
      this._drawFallback2D();
      return;
    }
    const w = Math.max(160, this.container.clientWidth);
    const h = Math.max(160, this.container.clientHeight);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(w, h);
  }

  setTheme(mode) {
    this.theme = mode === 'light' ? 'light' : 'dark';
    if (this.scene) {
      // Keep cozy warm-dark studio backdrop in both themes so warm lamps & pixel colors pop
      this.scene.background = new THREE.Color(this.theme === 'light' ? 0x221d30 : 0x161321);
    }
  }

  _clearGroup(grp) {
    while (grp.children.length > 0) {
      const ch = grp.children[0];
      grp.remove(ch);
      if (ch.children && ch.children.length) this._clearGroup(ch);
      if (ch.geometry) ch.geometry.dispose();
      if (ch.material) {
        const mats = Array.isArray(ch.material) ? ch.material : [ch.material];
        mats.forEach((m) => {
          if (m.map) m.map.dispose();
          m.dispose();
        });
      }
    }
  }

  _activeStationId(run) {
    if (!run || run.status !== 'running') return null;
    const p = String(run.current_phase || '').toLowerCase();
    const idx = Number(run.phase_index ?? -1);
    if (p.includes('章包') || p.includes('打包') || p.includes('pack') || idx === 0) return 'packing';
    if (p.includes('写') || p.includes('修订') || p.includes('draft') || p.includes('revise') || idx === 1) return 'drafting';
    if (p.includes('机械门') || p.includes('校验') || p.includes('gate') || idx === 2) return 'gate';
    if (p.includes('审稿') || p.includes('review') || idx === 3) return 'reviewing';
    return 'drafting';
  }

  updateState(state) {
    this.state = state;
    if (!this.webglOk) {
      this._drawFallback2D();
      return;
    }

    // Update wall signboard with book title
    if (this.signMesh && state.book && state.book.title) {
      const oldMap = this.signMesh.material.map;
      this.signMesh.material.map = createSignBoardTex(state.book.title);
      this.signMesh.material.needsUpdate = true;
      if (oldMap) oldMap.dispose();
    }

    this._clearGroup(this.dynamicGroup);
    this.shelfEntries = [];
    this.shelfByVol.clear();
    this.packetMeshes = [];
    this.packetCurve = null;

    const vols = state.volumes || [];
    const run = state.active_run || {};
    const activeVol = Number(run.volume || 0);
    const isRunning = run.status === 'running';
    const actStation = this._activeStationId(run);

    // 1. Build Volume Pixel Bookshelves along the Back Wall (-Z = -3.85)
    const count = Math.max(1, vols.length);
    const span = Math.min(7.6, Math.max(2.2, (count - 1) * 1.65));
    const startX = count === 1 ? 0 : -span / 2 + 0.5;
    const stepX = count === 1 ? 0 : span / (count - 1);
    let activeShelfPos = null;

    vols.forEach((vobj, vi) => {
      const theme = SHELF_THEMES[vi % SHELF_THEMES.length];
      const sx = startX + vi * stepX;
      const sz = -3.82;
      const isActVol = isRunning && Number(vobj.volume) === activeVol;
      const planned = Math.max(1, Number(vobj.planned || (vobj.chapters || []).length || 1));
      const completed = Math.min(planned, Number(vobj.completed || 0));
      const ratio = completed / planned;
      const isFull = ratio >= 1;

      const sGroup = new THREE.Group();
      sGroup.position.set(sx, 0.08, sz);
      this.dynamicGroup.add(sGroup);

      // Wooden Bookshelf Frame
      const fw = 1.24;
      const fh = 2.15;
      const fd = 0.62;
      const woodColor = isActVol ? 0x8f5b34 : 0x6b4327;
      sGroup.add(vox(fw, fh, 0.08, 0x4a2e1b, 0, fh / 2, -fd / 2 + 0.04)); // back panel
      sGroup.add(vox(0.10, fh, fd, woodColor, -fw / 2 + 0.05, fh / 2, 0)); // left side
      sGroup.add(vox(0.10, fh, fd, woodColor, fw / 2 - 0.05, fh / 2, 0));  // right side
      // 4 horizontal shelves
      [0.06, 0.72, 1.38, 2.08].forEach((sy) => {
        sGroup.add(vox(fw, 0.08, fd, woodColor, 0, sy, 0));
      });

      // Fill 3 tiers with colorful pixel books proportional to volume progress (24 book slots)
      const totalSlots = 24; // 3 tiers x 8 books
      const filledBooks = Math.round(ratio * totalSlots);
      const bookCols = [theme.spineA, theme.spineB, theme.spineC, '#f2ebd9'];
      for (let slot = 0; slot < filledBooks; slot++) {
        const tier = Math.floor(slot / 8);
        const colIdx = slot % 8;
        const bx = -0.44 + colIdx * 0.125;
        const bh = 0.36 + ((slot * 7 + vi * 3) % 4) * 0.045;
        const by = 0.10 + tier * 0.66 + bh / 2;
        const col = bookCols[(slot + vi) % bookCols.length];
        sGroup.add(vox(0.105, bh, 0.40, col, bx, by, 0.04));
      }

      // Top ornament: golden trophy star if volume 100% done, or glowing lamp if active
      if (isFull) {
        sGroup.add(vox(0.22, 0.06, 0.22, 0x3b2618, 0, 2.15, 0));
        sGroup.add(vox(0.14, 0.20, 0.14, 0xf5c851, 0, 2.28, 0));
      } else if (isActVol) {
        sGroup.add(vox(0.24, 0.18, 0.24, new THREE.MeshBasicMaterial({ color: 0x62b6ff }), 0, 2.22, 0, false, false));
      }

      // Floating Pixel Volume Tag above bookshelf
      const badge = createPixelBubbleSprite(
        vobj.label || `第${vobj.volume}卷`,
        `${completed}/${planned}章 · ${Math.round(ratio * 100)}%`,
        isActVol ? '#62b6ff' : (isFull ? '#3ad098' : theme.badge)
      );
      badge.position.set(0, 2.68, 0.12);
      badge.scale.set(1.75, 0.48, 1);
      sGroup.add(badge);

      // Subtle highlight light on active volume shelf
      let glowLight = null;
      if (isActVol) {
        glowLight = new THREE.PointLight(0x62b6ff, 1.4, 4.0);
        glowLight.position.set(0, 1.6, 0.8);
        sGroup.add(glowLight);
        activeShelfPos = new THREE.Vector3(sx, 1.25, sz + 0.35);
      }

      // v2 Event DAG Causal Highlight Cornice Ring + Light (hidden unless DAG anchor selected)
      const dagRingMat = new THREE.MeshBasicMaterial({ color: 0xf26d7d, transparent: true, opacity: 0.9 });
      const dagRing = vox(fw + 0.10, 0.08, fd + 0.10, dagRingMat, 0, fh + 0.03, 0, false, false);
      dagRing.visible = false;
      sGroup.add(dagRing);
      const dagLight = new THREE.PointLight(0xf26d7d, 0, 4.6);
      dagLight.position.set(0, 1.7, 0.95);
      sGroup.add(dagLight);

      // Invisible clickable hitbox
      const hitbox = vox(fw + 0.15, fh + 0.4, fd + 0.3, new THREE.MeshBasicMaterial({ visible: false }), 0, fh / 2, 0.1, false, false);
      hitbox.userData = {
        kind: 'shelf',
        volume: vobj.volume,
        volumeData: vobj,
        theme,
      };
      sGroup.add(hitbox);

      const entry = {
        volume: vobj.volume,
        group: sGroup,
        hitbox,
        pos: new THREE.Vector3(sx, 1.15, sz),
        badge,
        glowLight,
        dagRing,
        dagLight,
        isActive: isActVol,
      };
      this.shelfEntries.push(entry);
      this.shelfByVol.set(Number(vobj.volume), entry);
    });

    // 2. Floating Live Status Bubble above the Active Station
    if (isRunning && actStation && this.stationMap.has(actStation)) {
      const st = this.stationMap.get(actStation);
      const chTag = run.chapter ? `ch${run.chapter}` : `第${run.volume || 1}卷`;
      const bubbleTitle =
        actStation === 'packing' ? `📦 打包 ${chTag}` :
        actStation === 'drafting' ? `✍️ 执笔 ${chTag}` :
        actStation === 'gate' ? `⚙️ 机械门 ${chTag}` :
        `🔍 审稿 ${chTag}`;
      const bubble = createPixelBubbleSprite(
        bubbleTitle,
        run.current_phase || '运行中',
        actStation === 'gate' || actStation === 'packing' ? '#3ad098' : '#62b6ff'
      );
      bubble.position.copy(st.bubbleAnchor);
      this.dynamicGroup.add(bubble);
      this.activeBubble = bubble;
      this.activeBubbleBaseY = st.bubbleAnchor.y;
    } else {
      this.activeBubble = null;
    }

    // 3. Animated Flying Pixel Manuscript Packets when workflow is running
    if (isRunning) {
      const pPack = this.stationMap.get('packing').pos;
      const pWrite = this.stationMap.get('drafting').pos;
      const pGate = this.stationMap.get('gate').pos;
      const pRev = this.stationMap.get('reviewing').pos;
      const pShelf = activeShelfPos || (this.shelfEntries[0] ? this.shelfEntries[0].pos : new THREE.Vector3(0, 1.2, -3.5));

      let fromPos = pPack, toPos = pWrite;
      if (actStation === 'drafting') { fromPos = pPack; toPos = pWrite; }
      else if (actStation === 'gate') { fromPos = pWrite; toPos = pGate; }
      else if (actStation === 'reviewing') { fromPos = pGate; toPos = pRev; }
      else { fromPos = pRev; toPos = pShelf; }

      const mid = fromPos.clone().lerp(toPos, 0.5);
      mid.y += 1.45;
      this.packetCurve = new THREE.CatmullRomCurve3([fromPos.clone(), mid, toPos.clone()]);

      for (let i = 0; i < 4; i++) {
        const paper = new THREE.Group();
        paper.add(vox(0.24, 0.04, 0.30, new THREE.MeshBasicMaterial({ color: 0xfff8e6 }), 0, 0, 0, false, false));
        paper.add(vox(0.16, 0.05, 0.04, new THREE.MeshBasicMaterial({ color: 0x62b6ff }), 0, 0.01, -0.04, false, false));
        paper.userData = { tOffset: i / 4 };
        this.dynamicGroup.add(paper);
        this.packetMeshes.push(paper);
      }
    }

    // Rebuild pickables list
    this.pickables = [
      ...this.shelfEntries.map((s) => s.hitbox),
      ...Array.from(this.stationMap.values()).map((st) => st.hitbox),
      this.signMesh,
      this.floorMesh,
    ].filter(Boolean);
  }

  focusOverview() {
    this.selectedVol = null;
    this.baseTheta = 0.62;
    this.targetSph.theta = 0.62;
    this.targetSph.phi = 0.96;
    this.targetSph.radius = 14.8;
    this.targetLookAt.set(0, 0.9, 0.2);
  }

  focusShelf(volNum) {
    const se = this.shelfByVol.get(Number(volNum));
    if (!se) return this.focusOverview();
    this.selectedVol = Number(volNum);
    this.targetLookAt.set(se.pos.x, 1.35, se.pos.z + 0.1);
    this.baseTheta = 0.14;
    this.targetSph.theta = 0.14;
    this.targetSph.phi = 1.18;
    this.targetSph.radius = 5.6;
  }

  focusPlanet(volNum) {
    return this.focusShelf(volNum);
  }

  focusVolume(volNum) {
    return this.focusShelf(volNum);
  }

  focusChapter(volNum) {
    return this.focusShelf(volNum);
  }

  focusStation(stationId) {
    const st = this.stationMap.get(stationId);
    if (!st) return this.focusOverview();
    this.selectedVol = null;
    this.targetLookAt.copy(st.pos);
    this.baseTheta = 0.48;
    this.targetSph.theta = 0.48;
    this.targetSph.phi = 1.04;
    this.targetSph.radius = 6.2;
  }

  focusActive() {
    const run = this.state && this.state.active_run;
    const sid = this._activeStationId(run);
    if (sid) {
      this.focusStation(sid);
    } else if (run && run.volume) {
      this.focusShelf(run.volume);
    } else {
      this.focusOverview();
    }
  }

  setDagHighlight(affectedVols = [], safeVols = []) {
    this.dagAffectedVols = new Set((affectedVols || []).map((x) => Number(x)));
    this.dagSafeVols = new Set((safeVols || []).map((x) => Number(x)));
  }

  _pickHover(clientX, clientY) {
    if (!this.webglOk || !this.pickables.length) return;
    this.raycaster.setFromCamera(this.pointer, this.camera);
    const hits = this.raycaster.intersectObjects(this.pickables, false);
    const hit = hits.length ? hits[0].object : null;
    const isInteractive = hit && (hit.userData.kind === 'shelf' || hit.userData.kind === 'station');
    this.hoveredMesh = isInteractive ? hit : null;
    this.renderer.domElement.style.cursor = isInteractive ? 'pointer' : (this.dragging ? 'grabbing' : 'grab');
    if (this.onHover) {
      this.onHover(isInteractive ? hit.userData : null, clientX, clientY);
    }
  }

  _pickClick() {
    if (!this.webglOk || !this.pickables.length) return;
    this.raycaster.setFromCamera(this.pointer, this.camera);
    const hits = this.raycaster.intersectObjects(this.pickables, false);
    if (!hits.length) return;
    const ud = hits[0].object.userData;
    if (ud.kind === 'shelf') {
      this.focusShelf(ud.volume);
      if (this.onSelect) this.onSelect(ud);
    } else if (ud.kind === 'station') {
      this.focusStation(ud.stationId);
      if (this.onSelect) this.onSelect(ud);
    } else if (ud.kind === 'room') {
      this.focusOverview();
      if (this.onSelect) this.onSelect({ kind: 'room' });
    }
  }

  _animate() {
    if (this.disposed) return;
    requestAnimationFrame(() => this._animate());
    if (document.hidden) return;

    const dt = Math.min(this.clock.getDelta(), 0.05);
    const t = this.clock.elapsedTime;
    const run = this.state && this.state.active_run;
    const isRunning = run && run.status === 'running';
    const actStation = this._activeStationId(run);

    // Gentle front-facing breathing sway when autoOrbit is ON (never swings behind walls!)
    if (this.autoOrbit && !this.dragging && this.selectedVol === null) {
      this.targetSph.theta = this.baseTheta + Math.sin(t * 0.28) * 0.16;
    }

    this.sph.theta += (this.targetSph.theta - this.sph.theta) * 0.08;
    this.sph.phi += (this.targetSph.phi - this.sph.phi) * 0.08;
    this.sph.radius += (this.targetSph.radius - this.sph.radius) * 0.08;
    this.lookAt.lerp(this.targetLookAt, 0.08);

    const sinPhi = Math.sin(this.sph.phi);
    this.camera.position.set(
      this.lookAt.x + this.sph.radius * sinPhi * Math.sin(this.sph.theta),
      this.lookAt.y + this.sph.radius * Math.cos(this.sph.phi),
      this.lookAt.z + this.sph.radius * sinPhi * Math.cos(this.sph.theta)
    );
    this.camera.lookAt(this.lookAt);

    // 1. Animate Writer Character (fast typing when drafting, gentle idle breath otherwise)
    const wSt = this.stationMap.get('drafting');
    if (wSt && wSt.char) {
      const typing = isRunning && actStation === 'drafting';
      const spd = typing ? 14 : 2.2;
      const amp = typing ? 0.24 : 0.04;
      wSt.char.leftArm.rotation.x = -0.95 + Math.sin(t * spd) * amp;
      wSt.char.rightArm.rotation.x = -0.95 + Math.cos(t * spd) * amp;
      wSt.char.headGroup.rotation.x = typing ? Math.sin(t * 5.2) * 0.08 : Math.sin(t * 1.4) * 0.03;
      wSt.char.headGroup.rotation.y = typing ? Math.sin(t * 2.6) * 0.09 : Math.sin(t * 0.8) * 0.08;
      wSt.light.intensity = typing ? 2.6 + Math.sin(t * 6) * 0.35 : 1.9 + Math.sin(t * 1.5) * 0.1;
    }

    // 2. Animate Reviewer Character (inspecting manuscript when reviewing)
    const rSt = this.stationMap.get('reviewing');
    if (rSt && rSt.char) {
      const reviewing = isRunning && actStation === 'reviewing';
      rSt.char.headGroup.rotation.x = reviewing ? 0.16 + Math.sin(t * 3.8) * 0.06 : Math.sin(t * 1.2 + 1) * 0.04;
      rSt.char.rightArm.rotation.x = reviewing ? -0.95 + Math.sin(t * 7.5) * 0.18 : -0.88;
      rSt.light.intensity = reviewing ? 2.2 + Math.sin(t * 5) * 0.3 : 1.1;
    }

    // 3. Animate Mechanical QC Gate Stamp Press
    const gSt = this.stationMap.get('gate');
    if (gSt && gSt.stampArm) {
      const gating = isRunning && actStation === 'gate';
      gSt.stampArm.position.y = gating ? 1.50 + Math.abs(Math.sin(t * 7.5)) * 0.24 : 1.66;
      gSt.light.intensity = gating ? 2.0 + Math.sin(t * 8) * 0.6 : 0.6;
      gSt.beacon.material.color.setHex(gating ? 0x62b6ff : 0x3ad098);
    }

    // 4. Animate Packing Beacon
    const pSt = this.stationMap.get('packing');
    if (pSt && pSt.light) {
      const packing = isRunning && actStation === 'packing';
      pSt.light.intensity = packing ? 2.0 + Math.sin(t * 8) * 0.6 : 0.45;
      pSt.beacon.scale.setScalar(packing ? 1.15 + Math.sin(t * 8) * 0.15 : 1.0);
    }

    // 5. Rising Pixel Coffee Steam
    for (const sp of this.steamParticles) {
      const u = (t * 0.45 + sp.userData.phase) % 1;
      sp.position.y = sp.userData.baseY + u * 0.58;
      sp.position.x = 0.65 + Math.sin(t * 2.4 + sp.userData.phase) * 0.05;
      sp.material.opacity = Math.sin(u * Math.PI) * 0.55;
      const sc = 0.7 + u * 0.6;
      sp.scale.set(sc, sc, sc);
    }

    // 6. Hover/Select scale highlight & v2 Event DAG causal beacon on Volume Bookshelves
    const hasDagSel = this.dagAffectedVols.size > 0 || this.dagSafeVols.size > 0;
    for (const se of this.shelfEntries) {
      const isDagAff = this.dagAffectedVols.has(Number(se.volume));
      const isDagSafe = !isDagAff && this.dagSafeVols.has(Number(se.volume));
      const boost = se.hitbox === this.hoveredMesh ? 1.05 : (this.selectedVol === se.volume || isDagAff ? 1.045 : 1.0);
      this._tmpScale.set(boost, boost, boost);
      se.group.scale.lerp(this._tmpScale, 0.16);
      if (se.dagRing && se.dagLight) {
        if (hasDagSel && isDagAff) {
          se.dagRing.visible = true;
          se.dagRing.material.color.setHex(0xf26d7d);
          se.dagRing.material.opacity = 0.65 + Math.sin(t * 5.2) * 0.3;
          se.dagLight.color.setHex(0xf26d7d);
          se.dagLight.intensity = 1.6 + Math.sin(t * 5.2) * 0.7;
        } else if (hasDagSel && isDagSafe) {
          se.dagRing.visible = true;
          se.dagRing.material.color.setHex(0x3ad098);
          se.dagRing.material.opacity = 0.55;
          se.dagLight.color.setHex(0x3ad098);
          se.dagLight.intensity = 0.75;
        } else {
          se.dagRing.visible = false;
          se.dagLight.intensity = 0;
        }
      }
    }

    // 7. Floating Active Bubble Bobbing
    if (this.activeBubble) {
      this.activeBubble.position.y = this.activeBubbleBaseY + Math.sin(t * 3.2) * 0.09;
    }

    // 8. Flying Pixel Paper Packets between stations
    if (this.packetCurve && this.packetMeshes.length) {
      for (const pm of this.packetMeshes) {
        const u = (t * 0.42 + pm.userData.tOffset) % 1;
        this.packetCurve.getPointAt(u, pm.position);
        pm.rotation.y = t * 2.2 + pm.userData.tOffset * 6;
        pm.rotation.z = Math.sin(t * 4 + pm.userData.tOffset * 5) * 0.25;
      }
    }

    this.renderer.render(this.scene, this.camera);
  }
}

// ---------- HUD Rendering ----------
class WorkshopUI {
  constructor() {
    this.state = null;
    this._lastSceneSig = '';
    this._lastUiSig = '';
    this._lastShelfSig = '';
    this._lastShelfVol = 0;
    this._lastPillsSig = '';
    this._lastProjectRoot = '';
    this._lastRunId = '';
    this.activeTab = 'current';
    this.selectedVol = 0; // 0 = all
    this.selectedChapter = null;
    this.theme = 'dark';
    this.transportLabel = '离线快照';
    this.mcpApp = null;
    this.mcpProject = null;
    this.pinnedProject = null;
    this.pollTimer = null;

    // Book-like chapter reader state
    this.readerOpen = false;
    this.readerTocOpen = false;
    this.readerTheme = 'paper';
    this.readerMode = 'scroll'; // 'scroll' | 'page'
    this.readerFont = 'serif'; // 'serif' | 'sans'
    this.readerFontSize = 18;
    this.readerCurrent = null; // { volume, chapter }
    this.readerData = null;
    this.readerPages = [];
    this.readerPageIdx = 0;
    this.readerCache = new Map();
    this.readerReqSeq = 0;
    this._readerWheelLock = 0;
    this._loadReaderPrefs();

    // v2 Four Real-Time Narrative Radars state
    this.v2RadarOpen = false;
    this.v2RadarFull = false;
    this.selectedEcgKey = null;
    this.selectedForeshadowId = null;
    this.selectedEpistemicActor = null;
    this.selectedDagEventId = null;
    this.dagAffectedChKeys = new Set();
    this.dagSafeChKeys = new Set();

    this.els = {
      title: document.getElementById('book-title'),
      demoBadge: document.getElementById('demo-badge'),
      statusPill: document.getElementById('run-status-pill'),
      syncPill: document.getElementById('sync-pill'),
      stageWrap: document.getElementById('three-stage'),
      tooltip: document.getElementById('node-tooltip'),
      planetInspector: document.getElementById('planet-inspector'),
      paneCurrent: document.getElementById('pane-current'),
      paneOverall: document.getElementById('pane-overall'),
      paneTokens: document.getElementById('pane-tokens'),
      paneEvents: document.getElementById('pane-events'),
      btnFocus: document.getElementById('btn-focus'),
      btnOverview: document.getElementById('btn-overview'),
      btnOrbit: document.getElementById('btn-orbit'),
      btnLeft: document.getElementById('btn-left'),
      btnRight: document.getElementById('btn-right'),
      btnZen: document.getElementById('btn-zen'),
      btnV2Radar: document.getElementById('btn-v2-radar'),
      v2RadarDock: document.getElementById('v2-radar-dock'),
      v2rMetaPills: document.getElementById('v2r-meta-pills'),
      v2rBtnSplit: document.getElementById('v2r-btn-split'),
      v2rBtnFull: document.getElementById('v2r-btn-full'),
      v2rBtnTopo: document.getElementById('v2r-btn-topo'),
      v2rBtnClose: document.getElementById('v2r-btn-close'),
      radarTension: document.getElementById('radar-tension'),
      radarForeshadow: document.getElementById('radar-foreshadow'),
      radarEpistemic: document.getElementById('radar-epistemic'),
      radarDag: document.getElementById('radar-dag'),
      hudDock: document.querySelector('.hud-dock'),
      handleLeft: document.getElementById('handle-left'),
      handleRight: document.getElementById('handle-right'),
      workspace: document.querySelector('.workspace'),
      btnTheme: document.getElementById('btn-theme'),
      btnImport: document.getElementById('btn-import'),
      fileInput: document.getElementById('json-file-input'),
      volPills: document.getElementById('vol-pills'),
      tabBtns: Array.from(document.querySelectorAll('[data-tab]')),
      // Book reader elements
      brModal: document.getElementById('book-reader-modal'),
      brProgressFill: document.getElementById('br-progress-fill'),
      brBtnToc: document.getElementById('br-btn-toc'),
      brCrumb: document.getElementById('br-crumb'),
      brModeScroll: document.getElementById('br-mode-scroll'),
      brModePage: document.getElementById('br-mode-page'),
      brFontDec: document.getElementById('br-font-dec'),
      brFontVal: document.getElementById('br-font-val'),
      brFontInc: document.getElementById('br-font-inc'),
      brBtnFont: document.getElementById('br-btn-font'),
      brSwatches: Array.from(document.querySelectorAll('.br-swatch')),
      brBtnClose: document.getElementById('br-btn-close'),
      brToc: document.getElementById('br-toc'),
      brTocClose: document.getElementById('br-toc-close'),
      brTocList: document.getElementById('br-toc-list'),
      brViewport: document.getElementById('br-viewport'),
      brPaper: document.getElementById('br-paper'),
      brRhLeft: document.getElementById('br-rh-left'),
      brRhRight: document.getElementById('br-rh-right'),
      brContent: document.getElementById('br-content'),
      brRfLeft: document.getElementById('br-rf-left'),
      brRfRight: document.getElementById('br-rf-right'),
      brPagePrevZone: document.getElementById('br-page-prev-zone'),
      brPageNextZone: document.getElementById('br-page-next-zone'),
      brPrevCh: document.getElementById('br-prev-ch'),
      brNextCh: document.getElementById('br-next-ch'),
      brFootInfo: document.getElementById('br-foot-info'),
    };

    // Panel visibility state (auto-collapse right panel on medium widths to preserve 3D space)
    const initW = window.innerWidth || 1200;
    this.showLeft = true;
    this.showRight = initW >= 1140;
    this.zenMode = false;

    const prefersLight = window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches;
    this.setTheme(prefersLight ? 'light' : 'dark', false);

    this.stage = new PixelOfficeStage(
      this.els.stageWrap,
      (ud, x, y) => this._handleHover(ud, x, y),
      (ud) => this._handleSelect(ud)
    );
    this.stage.setTheme(this.theme);

    this._bindControls();
    this._bindReaderControls();
    this._applyReaderPrefs();
    this._syncPanelLayout();
    this._bootstrapTransport();
  }

  _syncPanelLayout() {
    const ws = this.els.workspace;
    if (!ws) return;
    const hideL = this.zenMode || !this.showLeft;
    const hideR = this.zenMode || !this.showRight;
    ws.classList.toggle('hide-left', hideL);
    ws.classList.toggle('hide-right', hideR);
    ws.classList.toggle('zen-mode', this.zenMode);
    if (this.els.btnLeft) this.els.btnLeft.classList.toggle('active', !hideL);
    if (this.els.btnRight) this.els.btnRight.classList.toggle('active', !hideR);
    if (this.els.btnZen) this.els.btnZen.classList.toggle('active', this.zenMode);
    if (this.els.handleLeft) this.els.handleLeft.textContent = hideL ? '›' : '‹';
    if (this.els.handleRight) this.els.handleRight.textContent = hideR ? '‹' : '›';
    setTimeout(() => this.stage && this.stage.resize(), 220);
  }

  setTheme(mode, syncStage = true) {
    this.theme = mode === 'light' ? 'light' : 'dark';
    document.documentElement.dataset.theme = this.theme;
    if (this.els.btnTheme) {
      this.els.btnTheme.textContent = this.theme === 'dark' ? '浅色' : '深色';
    }
    if (syncStage && this.stage) {
      this.stage.setTheme(this.theme);
    }
  }

  _bindControls() {
    this.els.btnFocus.addEventListener('click', () => this.stage.focusActive());
    this.els.btnOverview.addEventListener('click', () => {
      this.selectedVol = 0;
      this.stage.focusOverview();
      this._renderVolumePills();
      this._renderShelfInspector();
    });
    this.els.btnOrbit.addEventListener('click', () => {
      this.stage.autoOrbit = !this.stage.autoOrbit;
      this.els.btnOrbit.classList.toggle('active', this.stage.autoOrbit);
    });
    const toggleLeft = () => {
      if (this.zenMode) { this.zenMode = false; this.showLeft = true; }
      else this.showLeft = !this.showLeft;
      this._syncPanelLayout();
    };
    const toggleRight = () => {
      if (this.zenMode) { this.zenMode = false; this.showRight = true; }
      else this.showRight = !this.showRight;
      this._syncPanelLayout();
    };
    if (this.els.btnLeft) this.els.btnLeft.addEventListener('click', toggleLeft);
    if (this.els.btnRight) this.els.btnRight.addEventListener('click', toggleRight);
    if (this.els.handleLeft) this.els.handleLeft.addEventListener('click', toggleLeft);
    if (this.els.handleRight) this.els.handleRight.addEventListener('click', toggleRight);
    if (this.els.btnZen) {
      this.els.btnZen.addEventListener('click', () => {
        this.zenMode = !this.zenMode;
        this._syncPanelLayout();
      });
    }
    if (this.els.btnV2Radar) {
      this.els.btnV2Radar.addEventListener('click', () => this.openV2Radar(!this.v2RadarOpen));
    }
    if (this.els.v2rBtnSplit) {
      this.els.v2rBtnSplit.addEventListener('click', () => {
        this.v2RadarFull = false;
        this._syncV2RadarLayout();
      });
    }
    if (this.els.v2rBtnFull) {
      this.els.v2rBtnFull.addEventListener('click', () => {
        this.v2RadarFull = true;
        this._syncV2RadarLayout();
      });
    }
    if (this.els.v2rBtnTopo) {
      this.els.v2rBtnTopo.addEventListener('click', () => {
        this.openV2Radar(false);
        const tb = document.getElementById('btn-v2-topo');
        if (tb) tb.click();
      });
    }
    if (this.els.v2rBtnClose) {
      this.els.v2rBtnClose.addEventListener('click', () => this.openV2Radar(false));
    }
    this.els.btnTheme.addEventListener('click', () => {
      this.setTheme(this.theme === 'dark' ? 'light' : 'dark');
    });
    this.els.btnImport.addEventListener('click', () => this.els.fileInput.click());
    this.els.fileInput.addEventListener('change', (e) => {
      const f = e.target.files && e.target.files[0];
      if (!f) return;
      const reader = new FileReader();
      reader.onload = () => {
        try {
          const parsed = JSON.parse(String(reader.result));
          this.setTransport('手动载入 JSON');
          this.applyState(parsed);
        } catch (_) {}
      };
      reader.readAsText(f, 'utf-8');
    });

    this.els.tabBtns.forEach((btn) => {
      btn.addEventListener('click', () => {
        this.activeTab = btn.dataset.tab;
        this.els.tabBtns.forEach((b) => b.classList.toggle('active', b === btn));
        const isV2Tab = this.activeTab === 'v2radar';
        if (this.els.hudDock) this.els.hudDock.style.display = isV2Tab ? 'none' : '';
        if (isV2Tab) {
          this.openV2Radar(true);
        } else {
          if (this.v2RadarOpen && window.innerWidth < 920) this.openV2Radar(false);
          document.querySelectorAll('.hud-panel').forEach((p) => {
            p.classList.toggle('mobile-active', p.dataset.pane === this.activeTab);
          });
        }
      });
    });
  }

  openV2Radar(open = true) {
    this.v2RadarOpen = Boolean(open);
    if (!this.v2RadarOpen && this.activeTab === 'v2radar') {
      this.activeTab = 'current';
      if (this.els.hudDock) this.els.hudDock.style.display = '';
      this.els.tabBtns.forEach((b) => b.classList.toggle('active', b.dataset.tab === 'current'));
      document.querySelectorAll('.hud-panel').forEach((p) => p.classList.toggle('mobile-active', p.dataset.pane === 'current'));
    }
    this._syncV2RadarLayout();
    if (this.v2RadarOpen && this.state) {
      this._renderV2Radar();
    }
  }

  _syncV2RadarLayout() {
    const dock = this.els.v2RadarDock;
    if (!dock) return;
    dock.classList.toggle('open', this.v2RadarOpen);
    dock.classList.toggle('full', this.v2RadarOpen && this.v2RadarFull);
    dock.setAttribute('aria-hidden', this.v2RadarOpen ? 'false' : 'true');
    if (this.els.btnV2Radar) this.els.btnV2Radar.classList.toggle('active', this.v2RadarOpen);
    if (this.els.v2rBtnSplit) this.els.v2rBtnSplit.classList.toggle('active', !this.v2RadarFull);
    if (this.els.v2rBtnFull) this.els.v2rBtnFull.classList.toggle('active', this.v2RadarFull);
  }

  setTransport(label) {
    this.transportLabel = label;
    if (this.els.syncPill) this.els.syncPill.textContent = label;
  }

  async _bootstrapTransport() {
    if (window.__WORKSHOP_INITIAL_STATE__) {
      this.applyState(window.__WORKSHOP_INITIAL_STATE__);
    }

    const isHttp = location.protocol === 'http:' || location.protocol === 'https:';
    const isEmbeddedFrame = window.parent && window.parent !== window;

    if (isEmbeddedFrame) {
      try {
        const app = new App({ name: 'Novel Forge Workshop', version: '1.2.0' }, {});
        this.mcpApp = app;

        app.ontoolinput = ({ arguments: toolArgs }) => {
          if (toolArgs && toolArgs.project) {
            this.pinnedProject = toolArgs.project;
            this.mcpProject = toolArgs.project;
          } else {
            this.pinnedProject = null;
          }
        };
        app.ontoolresult = (result) => {
          const sc = result && result.structuredContent;
          if (sc && sc.project_root && !sc.demo_mode) this.mcpProject = sc.project_root;
          if (sc && sc.book && !sc.summary_only) {
            this.setTransport('MCP 实时同步');
            this.applyState(sc);
          } else if (sc && sc.summary_only) {
            this._pollMcpState();
          }
        };
        app.onhostcontextchanged = (ctx) => {
          if (ctx && ctx.theme) this.setTheme(ctx.theme);
        };

        await app.connect();
        const hc = app.getHostContext && app.getHostContext();
        if (hc && hc.theme) this.setTheme(hc.theme);
        this.setTransport('MCP 实时同步');
        if (this.els.btnImport) this.els.btnImport.style.display = 'none';

        this._pollMcpState();
        this.pollTimer = setInterval(() => this._pollMcpState(), 1200);
        return;
      } catch (_) {}
    }

    if (isHttp && (location.hostname === '127.0.0.1' || location.hostname === 'localhost')) {
      this.setTransport('本地实时同步');
      if (this.els.btnImport) this.els.btnImport.style.display = 'none';
      this._pollHttpState();
      this.pollTimer = setInterval(() => this._pollHttpState(), 1200);
      return;
    }

    this.setTransport('离线快照');
  }

  async _pollMcpState() {
    if (document.hidden || !this.mcpApp) return;
    try {
      // 仅当由带明确 project 参数的工具调用打开时才固定轮询该项目；否则自动跟随 MCP 最新活跃项目
      const args = this.pinnedProject ? { project: this.pinnedProject } : {};
      const res = await this.mcpApp.callServerTool({ name: 'get_workshop_state', arguments: args });
      const sc = res && res.structuredContent;
      if (sc && sc.book) {
        if (sc.project_root && !sc.demo_mode) {
          this.mcpProject = sc.project_root;
        }
        const nowStr = new Date().toTimeString().slice(0, 8);
        this.setTransport(`MCP 实时 · ${nowStr}`);
        this.applyState(sc);
      }
    } catch (_) {}
  }

  async _pollHttpState() {
    if (document.hidden) return;
    try {
      const r = await fetch('/api/state', { cache: 'no-store' });
      if (!r.ok) return;
      const data = await r.json();
      if (data && data.book) {
        const nowStr = new Date().toTimeString().slice(0, 8);
        this.setTransport(`本地实时 · ${nowStr}`);
        this.applyState(data);
      }
    } catch (_) {}
  }

  _computeSceneSig(st) {
    const r = st.active_run || {};
    const b = st.book || {};
    const vols = (st.volumes || []).map((v) =>
      `${v.volume}:${v.completed}/${v.planned}:` +
      (v.chapters || []).map((c) => c.status).join(',')
    ).join('|');
    return `${st.project_root || ''}|${b.title}|${r.run_id || ''}|${r.workflow || ''}|${r.status}|${r.volume}|${r.chapter}|${r.phase_index}|${r.current_phase}|${r.active_role || ''}|${b.completed_chapters}|${vols}`;
  }

  _computeUiSig(st, sceneSig) {
    const r = st.active_run || {};
    const t = st.tokens || {};
    const evs = st.events || [];
    const v2 = st.v2 || {};
    const vChars = (st.volumes || []).map((v) => `${v.volume}:${v.chars || 0}:${v.progress_pct || 0}`).join(',');
    const lastEv = evs.length ? `${evs.length}:${evs[0].ts || ''}:${evs[0].message || ''}` : '0';
    const phasesSig = (r.phases || []).map((p) => `${p.name}:${p.status}:${p.model || ''}`).join(',');
    return [
      sceneSig,
      st.updated_at || '',
      st.demo_mode ? 1 : 0,
      r.run_id || '',
      r.workflow_label || '',
      r.active_model || '',
      phasesSig,
      r.elapsed_sec || 0,
      r.run_completed || 0,
      r.run_total || 0,
      r.summary || '',
      t.accounting_mode || '',
      t.cumulative_total || 0,
      t.cumulative_cache_read || 0,
      t.run_total || 0,
      t.savings_pct || 0,
      t.zero_token_ops || 0,
      vChars,
      lastEv,
      (v2.world || {}).events || 0,
      (v2.pacing || {}).actual_tension || 0,
    ].join('||');
  }

  _resetForNewTask(isProjectSwitch) {
    this._lastSceneSig = '';
    this._lastUiSig = '';
    this._lastShelfSig = '';
    this._lastShelfVol = 0;
    this._lastPillsSig = '';
    this.selectedDagEventId = null;
    if (this.dagAffectedChKeys) this.dagAffectedChKeys.clear();
    if (this.dagSafeChKeys) this.dagSafeChKeys.clear();
    if (this.stage) this.stage.setDagHighlight([], []);
    if (this.els.paneEvents) this.els.paneEvents.scrollTop = 0;

    if (isProjectSwitch) {
      this.selectedVol = 0;
      this.selectedChapter = null;
      this.selectedEcgKey = null;
      this.selectedForeshadowId = null;
      this.readerCache.clear();
      this.readerCurrent = null;
      this.readerData = null;
      if (this.readerOpen) this.closeChapterReader();
      if (this.els.planetInspector) this.els.planetInspector.classList.remove('visible');
      if (this.stage) this.stage.focusOverview();
    }
  }

  applyState(st) {
    if (!st || !st.book) return;
    const first = !this.state;
    const nextProj = String(st.project_root || '');
    const nextRunId = String((st.active_run && st.active_run.run_id) || '');
    const isProjectSwitch = !first && nextProj && this._lastProjectRoot && nextProj !== this._lastProjectRoot;
    const isNewRun = !first && nextRunId && this._lastRunId && nextRunId !== this._lastRunId;

    if (isProjectSwitch || isNewRun) {
      this._resetForNewTask(Boolean(isProjectSwitch));
    }
    if (nextProj) this._lastProjectRoot = nextProj;
    if (nextRunId) this._lastRunId = nextRunId;

    this.state = st;
    const sig = this._computeSceneSig(st);
    if (first || isProjectSwitch || isNewRun || sig !== this._lastSceneSig) {
      this._lastSceneSig = sig;
      this.stage.updateState(st);
    } else {
      this.stage.state = st;
    }
    if (first || isProjectSwitch) {
      this.stage.focusOverview();
    }
    const uiSig = this._computeUiSig(st, sig);
    if (first || isProjectSwitch || isNewRun || uiSig !== this._lastUiSig) {
      this._lastUiSig = uiSig;
      this._renderAll();
    }
  }

  _handleHover(ud, clientX, clientY) {
    const tip = this.els.tooltip;
    if (!ud) {
      tip.classList.remove('visible');
      return;
    }
    if (ud.kind === 'shelf') {
      const v = ud.volumeData || {};
      tip.innerHTML = `
        <div class="tip-head">
          <span class="tip-vol">分卷书架 · VOL.${v.volume}</span>
          <span class="pill pill-active">${v.progress_pct || 0}%</span>
        </div>
        <div class="tip-title">${escHtml(v.label || `第${v.volume}卷`)}</div>
        <div class="tip-grid">
          <span>完稿 <b>${v.completed || 0}/${v.planned || 0} 章</b></span>
          <span>字数 <b>${v.chars ? fmtWords(v.chars) : '0 字'}</b></span>
        </div>
        <div style="margin-top:6px;font-size:11px;color:var(--accent)">点击书架放大并查看章节目录</div>
      `;
    } else if (ud.kind === 'station') {
      const run = (this.state && this.state.active_run) || {};
      const actId = this.stage._activeStationId(run);
      const isBusy = run.status === 'running' && actId === ud.stationId;
      tip.innerHTML = `
        <div class="tip-head">
          <span class="tip-vol">编辑部工位</span>
          <span class="pill ${isBusy ? 'pill-active' : 'pill-muted'}">${isBusy ? '工作中' : '待命'}</span>
        </div>
        <div class="tip-title">${escHtml(ud.label)}</div>
        <div style="font-size:11px;color:var(--muted);margin-bottom:4px">${escHtml(ud.role)}</div>
        <div style="font-size:11px;color:var(--fg)">${escHtml(ud.desc)}</div>
      `;
    } else {
      tip.classList.remove('visible');
      return;
    }
    const rect = this.els.stageWrap.getBoundingClientRect();
    const x = Math.min(rect.width - 236, Math.max(12, clientX - rect.left + 16));
    const y = Math.min(rect.height - 128, Math.max(12, clientY - rect.top - 12));
    tip.style.transform = `translate(${x}px, ${y}px)`;
    tip.classList.add('visible');
  }

  _handleSelect(ud) {
    if (!ud) return;
    if (ud.kind === 'shelf') {
      this.selectedVol = Number(ud.volume || 0);
      this._renderVolumePills();
      this._renderShelfInspector();
    } else if (ud.kind === 'room' || ud.kind === 'station') {
      this.selectedVol = 0;
      this._renderVolumePills();
      this._renderShelfInspector();
    }
  }

  _renderShelfInspector(force = false) {
    const el = this.els.planetInspector;
    if (!el) return;
    if (!this.selectedVol || !this.state) {
      el.classList.remove('visible');
      el.innerHTML = '';
      this._lastShelfSig = '';
      this._lastShelfVol = 0;
      return;
    }
    const vols = this.state.volumes || [];
    const v = vols.find((x) => Number(x.volume) === Number(this.selectedVol));
    if (!v) {
      el.classList.remove('visible');
      el.innerHTML = '';
      this._lastShelfSig = '';
      this._lastShelfVol = 0;
      return;
    }
    const chs = v.chapters || [];
    const selKey = this.selectedChapter ? this.selectedChapter.key : '';
    const shelfSig = [
      v.volume,
      v.label || '',
      v.completed || 0,
      v.planned || 0,
      v.chars || 0,
      v.progress_pct || 0,
      selKey,
      (v.acts || []).map((a) => `${a[0]}-${a[1]}`).join(','),
      chs.map((c) => `${c.ch}:${c.status}:${c.chars || 0}:${c.tokens || 0}:${c.title || ''}`).join('|'),
    ].join('::');

    if (!force && shelfSig === this._lastShelfSig && el.classList.contains('visible')) {
      return;
    }

    const prevGrid = el.querySelector('.pi-ch-grid');
    const keepScroll = this._lastShelfVol === Number(v.volume) && prevGrid ? prevGrid.scrollTop : 0;

    const theme = SHELF_THEMES[(v.volume - 1) % SHELF_THEMES.length];
    const vTokens = chs.reduce((acc, c) => acc + Number(c.tokens || 0), 0);
    const acts = v.acts || [];

    const actsHtml = acts.length
      ? `<div class="pi-acts">${acts.map((rg, idx) => {
          const lo = rg[0], hi = rg[1];
          const inAct = chs.filter((c) => c.ch >= lo && c.ch <= hi);
          const doneCnt = inAct.filter((c) => c.status === 'done' || c.status === 'warning').length;
          const pct = inAct.length ? Math.round((doneCnt / inAct.length) * 100) : 0;
          return `
            <div class="pi-act">
              <div class="pi-act-top"><span>第 ${idx + 1} 幕</span><span class="mono muted">ch${lo}–${hi} · ${doneCnt}/${inAct.length}</span></div>
              <div class="bar-track thin"><div class="bar-fill bar-ok" style="width:${pct}%"></div></div>
            </div>`;
        }).join('')}</div>`
      : '';

    const chListHtml = chs.map((c) => {
      const sm = STATUS_META[c.status] || STATUS_META.pending;
      const dotCls = c.status === 'done' ? 'c-ok' : ACTIVE_STATUSES.has(c.status) ? 'c-act' : c.status === 'warning' ? 'c-warn' : 'c-pend';
      const isAct = selKey === `v${v.volume}-c${c.ch}`;
      return `
        <button class="pi-ch${isAct ? ' active' : ''}" data-v="${v.volume}" data-c="${c.ch}" title="点击阅读：第${c.ch}章 ${escHtml(c.title)}">
          <i class="pi-dot ${dotCls}"></i>
          <span class="pi-num mono">${String(c.ch).padStart(2, '0')}</span>
          <span class="pi-title">${escHtml(c.title || `第${c.ch}章`)}</span>
          <span class="pi-meta mono muted">${c.chars ? fmtCompact(c.chars) + '字' : sm.label}</span>
        </button>`;
    }).join('');

    el.innerHTML = `
      <div class="pi-head">
        <div class="pi-id">
          <span class="pi-orb" style="border-radius:6px;background:linear-gradient(135deg, ${theme.spineC}, ${theme.spineA} 55%, ${theme.base})"></span>
          <div>
            <div class="pi-name">${escHtml(v.label || `第${v.volume}卷`)} 书架 <span class="pill pill-active mono">${v.progress_pct || 0}%</span></div>
            <div class="pi-sub mono muted">${v.completed || 0}/${v.planned || 0} 章 · ${fmtWords(v.chars || 0)}${vTokens ? ` · 耗 ${fmtCompact(vTokens)} tok` : ''} · 点击章节阅读正文</div>
          </div>
        </div>
        <div class="pi-actions">
          <button class="tbtn" id="pi-btn-overview">返回全景</button>
          <button class="tbtn" id="pi-btn-close" title="关闭书架详情">×</button>
        </div>
      </div>
      ${actsHtml}
      <div class="pi-ch-grid">${chListHtml}</div>
    `;
    el.classList.add('visible');

    const newGrid = el.querySelector('.pi-ch-grid');
    if (newGrid && keepScroll > 0) {
      newGrid.scrollTop = keepScroll;
    }
    this._lastShelfSig = shelfSig;
    this._lastShelfVol = Number(v.volume);

    const btnOv = el.querySelector('#pi-btn-overview');
    const btnCl = el.querySelector('#pi-btn-close');
    const closeInspector = () => {
      this.selectedVol = 0;
      this.stage.focusOverview();
      this._renderVolumePills();
      this._renderShelfInspector(true);
    };
    if (btnOv) btnOv.addEventListener('click', closeInspector);
    if (btnCl) btnCl.addEventListener('click', closeInspector);

    el.querySelectorAll('.pi-ch').forEach((btn) => {
      btn.addEventListener('click', () => {
        const vn = Number(btn.dataset.v);
        const cn = Number(btn.dataset.c);
        const chObj = chs.find((x) => x.ch === cn);
        if (chObj) {
          this.selectedChapter = { key: `v${vn}-c${cn}`, volume: vn, volumeLabel: v.label, chapter: chObj };
          el.querySelectorAll('.pi-ch.active').forEach((b) => b.classList.remove('active'));
          btn.classList.add('active');
          this._renderOverall();
          this.openChapterReader(vn, cn);
        }
      });
    });
  }

  _renderAll() {
    const st = this.state;
    const b = st.book || {};
    const run = st.active_run || {};

    this.els.title.textContent = `《${b.title || '未命名长篇'}》`;
    this.els.demoBadge.style.display = st.demo_mode ? 'inline-flex' : 'none';

    const statusMap = {
      running: { text: `${run.workflow_label || '运行中'}`, cls: 'running' },
      completed: { text: '已完成', cls: 'ok' },
      warning: { text: '完成（含告警）', cls: 'warn' },
      failed: { text: '中断异常', cls: 'err' },
      // 心跳超时被后端置为 interrupted（详见 workshop_telemetry._refresh_running_elapsed），黄色警示而非灰色待命
      interrupted: { text: '任务中断', cls: 'warn' },
      idle: { text: '编辑部待命', cls: 'idle' },
    };
    const sm = statusMap[run.status] || statusMap.idle;
    this.els.statusPill.className = `status-pill status-${sm.cls}`;
    this.els.statusPill.innerHTML = `<span class="dot"></span>${escHtml(sm.text)}`;

    this._renderVolumePills();
    this._renderShelfInspector();
    this._renderCurrent();
    this._renderOverall();
    this._renderTokens();
    this._renderEvents();
    this._syncDagSelectionFromState();
    if (this.v2RadarOpen || this.activeTab === 'v2radar') {
      this._renderV2Radar();
    }
  }

  _renderVolumePills() {
    const vols = (this.state && this.state.volumes) || [];
    const pillsSig = `${this.selectedVol}|` + vols.map((v) => `${v.volume}:${v.label}`).join(',');
    if (pillsSig === this._lastPillsSig) return;
    this._lastPillsSig = pillsSig;
    const html = [
      `<button class="vpill ${this.selectedVol === 0 ? 'active' : ''}" data-vol="0">全景</button>`,
      ...vols.map((v) => `<button class="vpill ${this.selectedVol === v.volume ? 'active' : ''}" data-vol="${v.volume}">${escHtml(v.label)}</button>`),
    ].join('');
    this.els.volPills.innerHTML = html;
    this.els.volPills.querySelectorAll('.vpill').forEach((btn) => {
      btn.addEventListener('click', () => {
        const vn = Number(btn.dataset.vol);
        this.selectedVol = vn;
        if (vn === 0) this.stage.focusOverview();
        else this.stage.focusShelf(vn);
        this._renderVolumePills();
        this._renderShelfInspector();
      });
    });
  }

  _renderCurrent() {
    const run = this.state.active_run || {};
    const phases = run.phases || [];
    const targetTxt = run.chapter
      ? `第 ${run.volume} 卷 · 第 ${run.chapter} 章${run.chapter_title ? `《${run.chapter_title}》` : ''}`
      : (run.volume ? `第 ${run.volume} 卷` : '尚未指定目标');

    const modelBadge = (m) => {
      const low = String(m || '').toLowerCase();
      if (low.includes('0') || low.includes('zero')) return '<span class="mtag m-zero">0-Token</span>';
      if (low.includes('lite')) return '<span class="mtag m-lite">flash_lite</span>';
      if (low.includes('flash')) return '<span class="mtag m-flash">flash</span>';
      return '<span class="mtag m-main">主模型</span>';
    };

    const phaseHtml = phases.length
      ? `<div class="stepper">${phases.map((p, i) => `
          <div class="step step-${escHtml(p.status || 'pending')}">
            <span class="step-idx">${p.status === 'done' ? '✓' : i + 1}</span>
            <span class="step-name">${escHtml(p.name)}</span>
            ${modelBadge(p.model)}
          </div>`).join('')}</div>`
      : '<div class="empty-hint">启动任意工作流后，像素编辑部各工位将实时联动。</div>';

    const pct = Math.min(100, Math.max(0, Number(run.run_progress_pct || 0)));
    this.els.paneCurrent.innerHTML = `
      <div class="card-head">
        <span class="card-kicker">当前进度 · ACTIVE WORKFLOW</span>
        <span class="mono muted">${run.run_completed || 0}/${run.run_total || 0}</span>
      </div>
      <div class="cur-target">${escHtml(targetTxt)}</div>
      <div class="cur-sub">
        <span>当前阶段：<b>${escHtml(run.current_phase || '待命')}</b></span>
        ${modelBadge(run.active_model)}
      </div>
      <div class="bar-track"><div class="bar-fill bar-active" style="width:${pct}%"></div></div>
      <div class="kv-row">
        <div><span class="k">活跃角色</span><span class="v">${escHtml(run.active_role || '待命')}</span></div>
        <div><span class="k">已耗时</span><span class="v mono">${fmtDuration(run.elapsed_sec)}</span></div>
        <div><span class="k">预计剩余</span><span class="v mono">${fmtDuration(run.eta_sec)}</span></div>
      </div>
      ${phaseHtml}
      ${run.summary ? `<div class="run-note">${escHtml(run.summary)}</div>` : ''}
    `;
  }

  _renderOverall() {
    const b = this.state.book || {};
    const vols = this.state.volumes || [];
    const pct = Math.min(100, Math.max(0, Number(b.overall_progress_pct || 0)));
    const circ = 2 * Math.PI * 26;
    const dash = circ * (1 - pct / 100);

    const volRows = vols.map((v) => {
      // 渲染全部章节格（.cell-strip 为 flex-wrap 自适应换行，百万字 8 卷×100 章规模 ≤1000 格可接受），避免第 61 章起状态点静默消失
      const cells = (v.chapters || []).map((c) => {
        const cls = ACTIVE_STATUSES.has(c.status) ? 'c-act' : c.status === 'done' ? 'c-ok' : c.status === 'warning' ? 'c-warn' : 'c-pend';
        const ck = `v${v.volume}-c${c.ch}`;
        const dagCls = this.dagAffectedChKeys.has(ck) ? ' dag-aff' : (this.dagSafeChKeys.has(ck) ? ' dag-safe' : '');
        return `<span class="cell ${cls}${dagCls}" data-v="${v.volume}" data-c="${c.ch}" title="${escHtml(v.label)} 第${c.ch}章 ${escHtml(c.title)}"></span>`;
      }).join('');
      return `
        <div class="vol-row" data-focus-vol="${v.volume}">
          <div class="vol-top">
            <span class="vol-name">${escHtml(v.label)}</span>
            <span class="mono muted">${v.completed}/${v.planned} 章 · ${fmtWords(v.chars)}</span>
            <span class="mono vol-pct">${v.progress_pct}%</span>
          </div>
          <div class="bar-track thin"><div class="bar-fill bar-ok" style="width:${Math.min(100, v.progress_pct)}%"></div></div>
          <div class="cell-strip">${cells}</div>
        </div>
      `;
    }).join('');

    const selBlock = this.selectedChapter ? `
      <div class="selected-ch">
        <span>已选焦点：<b>${escHtml(this.selectedChapter.volumeLabel)} 第 ${this.selectedChapter.chapter.ch} 章《${escHtml(this.selectedChapter.chapter.title)}》</b></span>
        <span style="display:inline-flex;align-items:center;gap:6px;flex-shrink:0">
          <span class="mono muted">${fmtNum(this.selectedChapter.chapter.chars)} 字</span>
          <button class="tbtn" id="btn-read-selected-ch" style="padding:2px 7px;font-size:11px">阅读</button>
        </span>
      </div>` : '';

    const prevOverallScroll = this.els.paneOverall.scrollTop;
    this.els.paneOverall.innerHTML = `
      <div class="card-head">
        <span class="card-kicker">整体进度 · BOOK PROGRESS</span>
        <span class="mono muted">${b.volume_count || vols.length} 卷规划</span>
      </div>
      <div class="overall-hero">
        <svg class="radial" viewBox="0 0 64 64">
          <circle class="r-bg" cx="32" cy="32" r="26" />
          <circle class="r-fg" cx="32" cy="32" r="26" stroke-dasharray="${circ.toFixed(1)}" stroke-dashoffset="${dash.toFixed(1)}" />
          <text x="32" y="36" text-anchor="middle" class="r-txt">${pct.toFixed(0)}%</text>
        </svg>
        <div class="overall-stats">
          <div class="big-stat"><span class="mono">${b.completed_chapters || 0}</span><small> / ${b.planned_chapters || 0} 章已落稿</small></div>
          <div class="sub-stat">总字数 <b>${fmtWords(b.total_chars)}</b> · 主角 <b>${escHtml(b.protagonist || '—')}</b></div>
          ${b.style_tone ? `<div class="tone-line">文风基调：${escHtml(b.style_tone)}</div>` : ''}
        </div>
      </div>
      ${selBlock}
      <div class="vol-list">${volRows || '<div class="empty-hint">暂无分卷细纲数据</div>'}</div>
    `;

    this.els.paneOverall.scrollTop = prevOverallScroll;
    const readSelBtn = this.els.paneOverall.querySelector('#btn-read-selected-ch');
    if (readSelBtn && this.selectedChapter) {
      readSelBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        this.openChapterReader(this.selectedChapter.volume, this.selectedChapter.chapter.ch);
      });
    }
    this.els.paneOverall.querySelectorAll('.cell').forEach((el) => {
      el.addEventListener('click', (e) => {
        e.stopPropagation();
        const vn = Number(el.dataset.v);
        this.selectedVol = vn;
        this.stage.focusShelf(vn);
        this._renderVolumePills();
        this._renderShelfInspector();
      });
    });
    this.els.paneOverall.querySelectorAll('[data-focus-vol]').forEach((el) => {
      el.addEventListener('click', () => {
        const vn = Number(el.dataset.focusVol);
        this.selectedVol = vn;
        this.stage.focusShelf(vn);
        this._renderVolumePills();
        this._renderShelfInspector();
      });
    });
  }

  _renderTokens() {
    const t = this.state.tokens || {};
    const tiers = t.tiers || {};
    const tMain = (tiers.inherit && tiers.inherit.tokens) || 0;
    const tFlash = (tiers.flash && tiers.flash.tokens) || 0;
    const tLite = (tiers.flash_lite && tiers.flash_lite.tokens) || 0;
    const total = Math.max(1, tMain + tFlash + tLite);

    const pMain = (tMain / total) * 100;
    const pFlash = (tFlash / total) * 100;
    const pLite = (tLite / total) * 100;

    const hist = (t.chapter_history || []).slice(-22);
    let sparkHtml = '<div class="empty-hint">完成章节后将展示每章 Token 波动柱图（验证零雪球膨胀）。</div>';
    if (hist.length) {
      const maxT = Math.max(...hist.map((h) => Number(h.tokens || 0)), 1);
      const bw = Math.max(6, Math.floor(240 / hist.length) - 2);
      const bars = hist.map((h, i) => {
        const bh = Math.max(4, Math.round((Number(h.tokens || 0) / maxT) * 44));
        const x = i * (bw + 2);
        const y = 48 - bh;
        return `<rect x="${x}" y="${y}" width="${bw}" height="${bh}" rx="2" class="spark-bar"><title>${escHtml(h.label)}: ${fmtNum(h.tokens)} tok (${fmtNum(h.chars)} 字)</title></rect>`;
      }).join('');
      const svgW = hist.length * (bw + 2);
      sparkHtml = `
        <div class="spark-wrap">
          <div class="spark-head"><span>单章 Token 趋势（近 ${hist.length} 章）</span><span class="mono muted">峰值 ${fmtCompact(maxT)}</span></div>
          <svg viewBox="0 0 ${Math.max(svgW, 120)} 50" class="spark-svg" preserveAspectRatio="none">${bars}</svg>
        </div>`;
    }

    const saveBadge = t.savings_pct > 0
      ? `<span class="save-badge">省耗 ${t.savings_pct}% · 约省 ${fmtCompact(t.saved_tokens)}</span>`
      : '<span class="save-badge muted">低耗引擎就绪</span>';

    const isActual = t.accounting_mode === 'transcript_actual';
    const modeTag = t.accounting_mode === 'demo_preview'
      ? '演示数据'
      : (isActual ? '实测账单' : '确定性估算');
    const cacheRead = Number(t.cumulative_cache_read || 0);
    const ioLine = cacheRead > 0
      ? `新入 ${fmtCompact(t.cumulative_input)} · 缓存读 ${fmtCompact(cacheRead)} · 出 ${fmtCompact(t.cumulative_output)}`
      : `入 ${fmtCompact(t.cumulative_input)} · 出 ${fmtCompact(t.cumulative_output)}`;
    const cacheLabel = (isActual && cacheRead > 0) ? 'Prompt 缓存' : '缓存命中';
    const cacheVal = (isActual && cacheRead > 0)
      ? `${t.prompt_cache_hit_pct || 0}%`
      : `${t.cache_hit_pct || 0}%`;

    this.els.paneTokens.innerHTML = `
      <div class="card-head">
        <span class="card-kicker">整体 Token 消耗 · ECONOMICS</span>
        <span class="muted small-tag" title="${isActual ? '来自 Antigravity 真实 transcript 账单（主数值为新入+输出净消耗）' : '确定性文本字符估算（未检测到本地 transcript 日志）'}">${modeTag}</span>
      </div>
      <div class="tok-hero">
        <div>
          <div class="tok-label">${isActual ? '全书净消耗（实测）' : '全书累计消耗'}</div>
          <div class="tok-big mono">${fmtCompact(t.cumulative_total)}</div>
          <div class="tok-io mono muted" title="${cacheRead > 0 ? `总上下文吞吐 ${fmtNum(t.cumulative_gross_total || (Number(t.cumulative_total || 0) + cacheRead))}（含 Prompt Cache 复用读取）` : ''}">${ioLine}</div>
        </div>
        <div class="tok-right">
          <div class="tok-label">本次工作流</div>
          <div class="tok-med mono">${fmtCompact(t.run_total)}</div>
          ${saveBadge}
        </div>
      </div>

      <div class="stacked-bar" title="主模型 / flash / flash_lite 占比">
        <span class="sb-main" style="width:${(tMain + tFlash + tLite) ? pMain : 0}%"></span>
        <span class="sb-flash" style="width:${(tMain + tFlash + tLite) ? pFlash : 0}%"></span>
        <span class="sb-lite" style="width:${(tMain + tFlash + tLite) ? pLite : 0}%"></span>
      </div>

      <div class="tier-grid">
        <div class="tier-item"><span class="sw sw-zero"></span><span>0-Token</span><b class="mono">${t.zero_token_ops || 0} 次</b></div>
        <div class="tier-item"><span class="sw sw-main"></span><span>主模型</span><b class="mono">${fmtCompact(tMain)}</b></div>
        <div class="tier-item"><span class="sw sw-flash"></span><span>flash</span><b class="mono">${fmtCompact(tFlash)}</b></div>
        <div class="tier-item"><span class="sw sw-lite"></span><span>flash_lite</span><b class="mono">${fmtCompact(tLite)}</b></div>
      </div>

      <div class="kpi-strip">
        <div><span class="k">均章 Token</span><span class="v mono">${t.avg_per_chapter ? fmtCompact(t.avg_per_chapter) : '—'}</span></div>
        <div><span class="k">${cacheLabel}</span><span class="v mono">${cacheVal}</span></div>
        <div><span class="k">均章包</span><span class="v mono">${t.avg_pack_chars ? fmtCompact(t.avg_pack_chars) + '字' : '—'}</span></div>
        <div><span class="k">审稿包</span><span class="v mono">${t.avg_review_pack_chars ? fmtCompact(t.avg_review_pack_chars) + '字' : '—'}</span></div>
      </div>

      ${sparkHtml}
    `;
  }

  _renderEvents() {
    const evs = (this.state.events || []).slice(0, 12);
    const items = evs.length
      ? evs.map((e) => `
          <div class="ev-row ev-${escHtml(e.level || 'info')}">
            <span class="ev-ts mono">${escHtml(e.ts || '')}</span>
            <span class="ev-dot"></span>
            <span class="ev-msg">${escHtml(e.message || '')}</span>
            ${e.tokens_delta ? `<span class="ev-tok mono">+${fmtCompact(e.tokens_delta)}</span>` : ''}
          </div>`).join('')
      : '<div class="empty-hint">暂无事件记录</div>';
    const prevEvScroll = this.els.paneEvents.scrollTop;
    this.els.paneEvents.innerHTML = `
      <div class="card-head">
        <span class="card-kicker">编辑部实时动态 · LIVE FEED</span>
        <span class="mono muted">${escHtml((this.state.updated_at || '').slice(11, 19))}</span>
      </div>
      <div class="ev-list">${items}</div>
    `;
    this.els.paneEvents.scrollTop = prevEvScroll;
  }

  // ---------- v2 Four Real-Time Narrative Radar Panels ----------
  _syncDagSelectionFromState() {
    const dag = ((this.state && this.state.v2) || {}).event_dag || {};
    const nodes = dag.nodes || [];
    if (!this.selectedDagEventId) {
      if (this.dagAffectedChKeys.size || this.dagSafeChKeys.size) {
        this.dagAffectedChKeys.clear();
        this.dagSafeChKeys.clear();
        if (this.stage) this.stage.setDagHighlight([], []);
      }
      return;
    }
    const found = nodes.find((n) => n.id === this.selectedDagEventId);
    if (!found) {
      this.selectedDagEventId = null;
      this.dagAffectedChKeys.clear();
      this.dagSafeChKeys.clear();
      if (this.stage) this.stage.setDagHighlight([], []);
      return;
    }
    this.dagAffectedChKeys = new Set((found.affected_chapters || []).map((x) => `v${x.volume}-c${x.chapter}`));
    const affVols = Array.from(new Set((found.affected_chapters || []).map((x) => x.volume)));
    if (Array.isArray(found.safe_chapters)) {
      this.dagSafeChKeys = new Set(found.safe_chapters.map((x) => `v${x.volume}-c${x.chapter}`));
      const safeVols = Array.from(new Set(found.safe_chapters.map((x) => x.volume))).filter((v) => !affVols.includes(v));
      if (this.stage) this.stage.setDagHighlight(affVols, safeVols);
    } else {
      const safeKeys = new Set();
      const safeVolSet = new Set();
      for (const v of ((this.state && this.state.volumes) || [])) {
        for (const c of (v.chapters || [])) {
          const ck = `v${v.volume}-c${c.ch}`;
          if (!this.dagAffectedChKeys.has(ck)) {
            safeKeys.add(ck);
            if (!affVols.includes(v.volume)) safeVolSet.add(v.volume);
          }
        }
      }
      this.dagSafeChKeys = safeKeys;
      if (this.stage) this.stage.setDagHighlight(affVols, Array.from(safeVolSet));
    }
  }

  _selectDagEvent(eventId) {
    this.selectedDagEventId = this.selectedDagEventId === eventId ? null : eventId;
    this._syncDagSelectionFromState();
    this._renderOverall();
    this._renderRadarEventDag((this.state && this.state.v2) || {});
  }

  _renderV2Radar() {
    const v2 = (this.state && this.state.v2) || {};
    const w = v2.world || {};
    const p = v2.pacing || {};
    const fr = v2.foreshadow_radar || {};
    const em = v2.epistemic_matrix || {};
    const nl = v2.next_lane || {};

    if (this.els.v2rMetaPills) {
      const pidCls = p.status === 'ACTION_REQUIRED' ? 'warn' : (p.status === 'BALANCED' ? 'ok' : '');
      const critCls = (fr.critical_count || 0) > 0 ? 'warn' : ((fr.echo_needed_count || 0) > 0 ? 'gold' : 'ok');
      this.els.v2rMetaPills.innerHTML = `
        <span class="v2r-chip ${w.enabled ? 'ok' : ''}">世界内核 ${w.enabled ? `${w.events || 0}事件` : '未启用'}</span>
        <span class="v2r-chip ${pidCls}">PID ${escHtml(p.status || 'NO_DATA')}</span>
        <span class="v2r-chip active">下章 Lane ${escHtml(nl.lane || 'B')}</span>
        <span class="v2r-chip ${critCls}">伏笔 活${fr.open_count || 0}/警${(fr.critical_count || 0) + (fr.echo_needed_count || 0)}</span>
        <span class="v2r-chip gold">反讽事实 ${em.irony_facts || 0}</span>
      `;
    }

    this._renderRadarTension(v2);
    this._renderRadarForeshadow(v2);
    this._renderRadarEpistemic(v2);
    this._renderRadarEventDag(v2);
  }

  _renderRadarTension(v2) {
    const el = this.els.radarTension;
    if (!el) return;
    const p = v2.pacing || {};
    const curve = p.tension_curve || [];
    const nl = v2.next_lane || {};
    const dirs = p.directives || [];

    const pidBadge = p.status === 'ACTION_REQUIRED'
      ? `<span class="v2r-chip warn">需调控 (${dirs.length})</span>`
      : (p.status === 'BALANCED' ? '<span class="v2r-chip ok">节律平衡</span>' : '<span class="v2r-chip">待落稿采样</span>');

    let bodyHtml = '<div class="empty-hint">暂无已落稿章节，完成首章正文后将实时绘制 6 维张力心电图与 PID 目标波形。</div>';
    if (curve.length) {
      const W = 450, H = 144, padL = 28, padR = 12, padT = 14, padB = 22;
      const plotW = W - padL - padR;
      const plotH = H - padT - padB;
      const xOf = (i) => curve.length === 1 ? padL + plotW / 2 : padL + (i / (curve.length - 1)) * plotW;
      const yOf = (val) => padT + plotH * (1 - Math.max(0, Math.min(100, Number(val || 0))) / 100);

      const gridLines = [0, 25, 50, 75, 100].map((gv) => {
        const gy = yOf(gv).toFixed(1);
        return `<line x1="${padL}" y1="${gy}" x2="${W - padR}" y2="${gy}" stroke="rgba(148,168,206,0.14)" stroke-dasharray="${gv === 50 ? '3 3' : ''}"/>
          <text x="${padL - 4}" y="${(Number(gy) + 3).toFixed(1)}" text-anchor="end" font-size="9" fill="#8898b2" class="mono">${gv}</text>`;
      }).join('');

      const breathPts = curve.map((d, i) => `${xOf(i).toFixed(1)},${yOf(d.breathing).toFixed(1)}`).join(' ');
      const breathArea = `${xOf(0).toFixed(1)},${yOf(0).toFixed(1)} ${breathPts} ${xOf(curve.length - 1).toFixed(1)},${yOf(0).toFixed(1)}`;
      const targetPts = curve.map((d, i) => `${xOf(i).toFixed(1)},${yOf(d.target ?? p.target_tension ?? 50).toFixed(1)}`).join(' ');
      const tensionPts = curve.map((d, i) => `${xOf(i).toFixed(1)},${yOf(d.tension).toFixed(1)}`).join(' ');

      const barW = Math.max(4, Math.min(12, Math.floor(plotW / Math.max(curve.length, 4)) - 4));
      const hookBars = curve.map((d, i) => {
        const cx = xOf(i);
        const hy = yOf(d.hook);
        const bh = Math.max(2, yOf(0) - hy);
        return `<rect x="${(cx - barW / 2).toFixed(1)}" y="${hy.toFixed(1)}" width="${barW}" height="${bh.toFixed(1)}" rx="1.5" fill="rgba(230,179,92,0.28)"><title>${escHtml(d.label || `ch${d.ch}`)} 钩子强度: ${d.hook}</title></rect>`;
      }).join('');

      const stepLbl = Math.max(1, Math.ceil(curve.length / 7));
      const dotsAndLabels = curve.map((d, i) => {
        const cx = xOf(i).toFixed(1);
        const cy = yOf(d.tension).toFixed(1);
        const key = `${d.vol || 1}-${d.ch}`;
        const isSel = this.selectedEcgKey === key || (!this.selectedEcgKey && i === curve.length - 1);
        const lblTxt = d.label || `ch${d.ch}`;
        const xLbl = (i % stepLbl === 0 || i === curve.length - 1)
          ? `<text x="${cx}" y="${H - 5}" text-anchor="middle" font-size="9" fill="${isSel ? '#e6b35c' : '#8898b2'}" class="mono">${escHtml(lblTxt)}</text>`
          : '';
        return `
          <circle class="ecg-dot" data-ecg-key="${key}" data-vol="${d.vol || 1}" data-ch="${d.ch}" cx="${cx}" cy="${cy}" r="${isSel ? 4.8 : 3.4}" fill="${isSel ? '#e6b35c' : '#62b6ff'}" stroke="#0d1322" stroke-width="1.4">
            <title>${escHtml(lblTxt)}｜张力 ${d.tension} · 目标 ${d.target ?? p.target_tension} · 呼吸 ${d.breathing} · 钩子 ${d.hook}</title>
          </circle>
          ${xLbl}`;
      }).join('');

      const selPt = curve.find((d) => `${d.vol || 1}-${d.ch}` === this.selectedEcgKey) || curve[curve.length - 1];
      const dirChips = dirs.length
        ? dirs.map((d) => `<span class="v2r-chip warn" title="${escHtml(d.action || '')}">${escHtml(d.code)}</span>`).join('')
        : `<span class="v2r-chip ok">下章建议 Lane ${escHtml(nl.lane || 'B')} · ${escHtml(((nl.reasons || [])[0]) || '节律稳定')}</span>`;

      bodyHtml = `
        <svg class="v2r-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet">
          <defs>
            <linearGradient id="ecgBreathGrad" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#3ad098" stop-opacity="0.24"/>
              <stop offset="100%" stop-color="#3ad098" stop-opacity="0.02"/>
            </linearGradient>
          </defs>
          ${gridLines}
          <polygon points="${breathArea}" fill="url(#ecgBreathGrad)"/>
          ${hookBars}
          <polyline points="${targetPts}" fill="none" stroke="#e6b35c" stroke-width="1.4" stroke-dasharray="4 3" opacity="0.82"/>
          <polyline points="${tensionPts}" fill="none" stroke="#62b6ff" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/>
          ${dotsAndLabels}
        </svg>
        <div class="ecg-legend">
          <span><i style="background:#62b6ff"></i>实测张力</span>
          <span><i style="background:#e6b35c"></i>PID 分形目标</span>
          <span><i style="background:#3ad098"></i>呼吸留白</span>
          <span><i style="background:rgba(230,179,92,0.55)"></i>章末钩子</span>
          <span class="mono" style="margin-left:auto;color:var(--fg)">${escHtml(selPt.label || `ch${selPt.ch}`)}: 张力<b>${selPt.tension}</b> / 目标${selPt.target ?? p.target_tension} / 钩子${selPt.hook}</span>
        </div>
        <div style="display:flex;gap:5px;flex-wrap:wrap;margin-top:2px">${dirChips}</div>
      `;
    }

    const pe = p.pid_error || {};
    el.innerHTML = `
      <div class="v2r-card-head">
        <span class="v2r-card-title">① 张力心电图 <span class="muted mono" style="font-weight:400">Tension ECG · PID</span></span>
        <div style="display:flex;gap:4px;align-items:center">${pidBadge}<span class="v2r-chip mono">${p.actual_tension || 0} / ${p.target_tension || 50}</span></div>
      </div>
      <div class="v2r-card-body">${bodyHtml}</div>
      <div class="v2r-foot">
        <span class="mono">P误差 ${pe.proportional ?? '—'} · I误差 ${pe.integral_recent ?? '—'}</span>
        <span>点击波形节点聚焦对应卷书架</span>
      </div>
    `;

    el.querySelectorAll('.ecg-dot').forEach((dot) => {
      dot.addEventListener('click', () => {
        this.selectedEcgKey = dot.getAttribute('data-ecg-key');
        const vn = Number(dot.getAttribute('data-vol') || 1);
        if (vn && this.stage) {
          this.selectedVol = vn;
          this.stage.focusShelf(vn);
          this._renderVolumePills();
        }
        this._renderRadarTension(v2);
      });
    });
  }

  _renderRadarForeshadow(v2) {
    const el = this.els.radarForeshadow;
    if (!el) return;
    const fr = v2.foreshadow_radar || {};
    const items = fr.items || [];
    const stateMeta = {
      CRITICAL_OVERDUE: { lbl: '红警逾期', cls: 'warn', color: '#f26d7d' },
      NEEDS_SUBTLE_ECHO: { lbl: '需微回响', cls: 'gold', color: '#e6b35c' },
      WINDOW_OPEN: { lbl: '回收窗开', cls: 'active', color: '#62b6ff' },
      HEALTHY: { lbl: '活跃健康', cls: 'ok', color: '#3ad098' },
      PAID_OFF: { lbl: '已回收', cls: '', color: '#93a1b8' },
    };

    let bodyHtml = '<div class="empty-hint">尚未检测到伏笔事件（运行 `ctx.py world-init` 并提交 `FORESHADOW_PLANT` 事件后自动激活声纳追踪）。</div>';
    if (items.length) {
      const openItems = items.filter((x) => x.status !== 'PAID_OFF');
      const cx = 76, cy = 76, R = 64;
      const rings = [
        { r: R, col: 'rgba(242,109,125,0.42)', dash: '3 3' },
        { r: R * 0.65, col: 'rgba(230,179,92,0.34)', dash: '3 3' },
        { r: R * 0.34, col: 'rgba(58,208,152,0.30)', dash: '' },
      ].map((rg) => `<circle cx="${cx}" cy="${cy}" r="${rg.r.toFixed(1)}" fill="none" stroke="${rg.col}" stroke-dasharray="${rg.dash}"/>`).join('');

      const blips = openItems.map((it, idx) => {
        const ang = (idx / Math.max(1, openItems.length)) * Math.PI * 2 - Math.PI / 2;
        // 越接近圆心越活跃 (heat=1)，越靠近外红圈越濒临遗忘逾期 (heat=0)
        const dist = 12 + (1 - Math.max(0, Math.min(1, Number(it.heat || 0)))) * (R - 14);
        const bx = cx + Math.cos(ang) * dist;
        const by = cy + Math.sin(ang) * dist;
        const sm = stateMeta[it.state] || stateMeta.HEALTHY;
        const isSel = this.selectedForeshadowId === it.id;
        return `
          <g class="fs-blip" data-fs-id="${escHtml(it.id)}">
            ${it.state === 'CRITICAL_OVERDUE' ? `<circle cx="${bx.toFixed(1)}" cy="${by.toFixed(1)}" r="8.5" fill="rgba(242,109,125,0.25)"/>` : ''}
            <circle cx="${bx.toFixed(1)}" cy="${by.toFixed(1)}" r="${isSel ? 5.5 : 4.2}" fill="${sm.color}" stroke="${isSel ? '#ffffff' : '#0d1322'}" stroke-width="1.4">
              <title>${escHtml(it.id)} · ${escHtml(it.summary)}（热度 ${Math.round((it.heat || 0) * 100)}%｜距回响 ${it.age_since_echo}/${it.ttl}）</title>
            </circle>
            <text x="${(bx + 6).toFixed(1)}" y="${(by + 3).toFixed(1)}" font-size="8.5" fill="${sm.color}" class="mono">${escHtml(it.id)}</text>
          </g>`;
      }).join('');

      const listHtml = items.map((it) => {
        const sm = stateMeta[it.state] || stateMeta.HEALTHY;
        const pct = Math.round(Math.max(0, Math.min(1, Number(it.heat || 0))) * 100);
        const isSel = this.selectedForeshadowId === it.id;
        return `
          <div class="fs-item ${isSel ? 'selected' : ''}" data-fs-id="${escHtml(it.id)}">
            <div class="fs-top">
              <b class="mono">${escHtml(it.id)}</b>
              <span class="v2r-chip ${sm.cls}">${sm.lbl}</span>
              <span class="mono muted">${it.status === 'PAID_OFF' ? `T${it.payoff_tick}` : `${pct}%`}</span>
            </div>
            <div class="fs-sum" title="${escHtml(it.summary)}">${escHtml(it.summary)}</div>
            <div class="bar-track thin" style="margin:2px 0 0"><div class="bar-fill" style="width:${pct}%;background:${sm.color}"></div></div>
          </div>`;
      }).join('');

      const selItem = items.find((x) => x.id === this.selectedForeshadowId) || items[0];
      bodyHtml = `
        <div class="fs-layout">
          <svg width="152" height="152" viewBox="0 0 152 152">
            <defs>
              <radialGradient id="fsBg" cx="50%" cy="50%" r="50%">
                <stop offset="0%" stop-color="#3ad098" stop-opacity="0.14"/>
                <stop offset="68%" stop-color="#e6b35c" stop-opacity="0.06"/>
                <stop offset="100%" stop-color="#f26d7d" stop-opacity="0.14"/>
              </radialGradient>
            </defs>
            <circle cx="${cx}" cy="${cy}" r="${R}" fill="url(#fsBg)"/>
            <line x1="${cx - R}" y1="${cy}" x2="${cx + R}" y2="${cy}" stroke="rgba(148,168,206,0.16)"/>
            <line x1="${cx}" y1="${cy - R}" x2="${cx}" y2="${cy + R}" stroke="rgba(148,168,206,0.16)"/>
            ${rings}
            <path d="M ${cx} ${cy} L ${cx + R * 0.7} ${cy - R * 0.7} A ${R} ${R} 0 0 1 ${cx + R} ${cy} Z" fill="rgba(58,208,152,0.09)"/>
            <text x="${cx}" y="10" text-anchor="middle" font-size="8" fill="#f26d7d">逾期红警外环</text>
            <text x="${cx}" y="${cy + 3}" text-anchor="middle" font-size="7.5" fill="#3ad098">100%</text>
            ${blips}
          </svg>
          <div class="fs-list">${listHtml}</div>
        </div>
        <div class="v2r-foot">
          <span class="mono">选中 ${escHtml(selItem.id)}: 埋设 T${selItem.planted_tick} · 上次回响 T${selItem.last_echo_tick} · 回收窗 T${selItem.target_min_tick}–${selItem.target_max_tick}</span>
          <span class="mono">余 TTL ${selItem.remaining_ttl ?? 0}</span>
        </div>
      `;
    }

    el.innerHTML = `
      <div class="v2r-card-head">
        <span class="v2r-card-title">② 伏笔衰减雷达 <span class="muted mono" style="font-weight:400">Chekhov TTL · T${fr.cur_tick || 0}</span></span>
        <div style="display:flex;gap:4px">
          <span class="v2r-chip ok">未收 ${fr.open_count || 0}</span>
          <span class="v2r-chip ${(fr.critical_count || 0) > 0 ? 'warn' : ''}">红警 ${fr.critical_count || 0}</span>
          <span class="v2r-chip ${(fr.echo_needed_count || 0) > 0 ? 'gold' : ''}">回响 ${fr.echo_needed_count || 0}</span>
        </div>
      </div>
      <div class="v2r-card-body">${bodyHtml}</div>
    `;

    el.querySelectorAll('[data-fs-id]').forEach((node) => {
      node.addEventListener('click', () => {
        const fid = node.getAttribute('data-fs-id');
        this.selectedForeshadowId = this.selectedForeshadowId === fid ? null : fid;
        this._renderRadarForeshadow(v2);
      });
    });
  }

  _renderRadarEpistemic(v2) {
    const el = this.els.radarEpistemic;
    if (!el) return;
    const em = v2.epistemic_matrix || {};
    const actors = em.actors || [];
    const facts = em.facts || [];
    const badgeOf = (st, val) => {
      const tip = val ? ` title="${escHtml(val)}"` : '';
      if (st === 'BELIEVES_TRUE') return `<span class="epi-badge epi-true"${tip}>✓ 已知</span>`;
      if (st === 'BELIEVES_FALSE') return `<span class="epi-badge epi-false"${tip}>✕ 误判</span>`;
      if (st === 'SUSPECTED') return `<span class="epi-badge epi-sus"${tip}>? 疑虑</span>`;
      return `<span class="epi-badge epi-unk"${tip}>▓ 迷雾</span>`;
    };

    let bodyHtml = '<div class="empty-hint">暂无三层认知事实记录（提交 `FACT_ASSERT` / `BELIEF_SET` 事件后自动构建角色认知迷雾矩阵）。</div>';
    let povDiag = '点击任意角色列高亮该 POV 已知与严禁泄露的迷雾盲区';
    if (facts.length && actors.length) {
      const selAc = this.selectedEpistemicActor && actors.includes(this.selectedEpistemicActor) ? this.selectedEpistemicActor : null;
      const filterChips = [
        `<button class="v2r-chip btn ${!selAc ? 'selected' : ''}" data-epi-actor="">全部视角</button>`,
        ...actors.map((ac) => `<button class="v2r-chip btn ${selAc === ac ? 'selected' : ''}" data-epi-actor="${escHtml(ac)}">${escHtml(ac)}</button>`),
      ].join('');

      const ths = [
        '<th>客观事实 / 真值</th>',
        ...actors.map((ac) => `<th class="${selAc === ac ? 'col-sel' : ''}" data-epi-actor="${escHtml(ac)}">${escHtml(ac)}</th>`),
        '<th>读者</th>',
      ].join('');

      const rows = facts.map((f) => {
        const tds = actors.map((ac) => {
          const cell = (f.cells || {})[ac] || { state: 'UNKNOWN', believed_value: '' };
          const hi = selAc === ac ? ' epi-col-hi' : '';
          return `<td class="${hi}">${badgeOf(cell.state, cell.believed_value || (cell.state === 'UNKNOWN' ? '该角色尚不知情（严禁泄密）' : f.truth_value))}</td>`;
        }).join('');
        const rTd = `<td>${badgeOf(f.reader_state, f.truth_value)}</td>`;
        return `
          <tr>
            <td class="epi-fact-cell" title="真值：${escHtml(f.truth_value || f.summary)}">
              <div class="epi-fact-id"><span class="mono">${escHtml(f.id)}</span>${f.dramatic_irony ? '<span class="v2r-chip gold" style="padding:0 4px;font-size:9px">反讽</span>' : ''}</div>
              <div class="epi-fact-sum">${escHtml(f.summary)}</div>
            </td>
            ${tds}
            ${rTd}
          </tr>`;
      }).join('');

      if (selAc) {
        let kn = 0, fa = 0, ug = 0;
        facts.forEach((f) => {
          const st = ((f.cells || {})[selAc] || {}).state || 'UNKNOWN';
          if (st === 'BELIEVES_TRUE') kn += 1;
          else if (st === 'BELIEVES_FALSE') fa += 1;
          else if (st === 'UNKNOWN') ug += 1;
        });
        povDiag = `POV「${selAc}」隔离检视：已知 ${kn} · 误判 ${fa} · 严禁泄密盲区 ${ug}`;
      }

      bodyHtml = `
        <div class="epi-filter">${filterChips}</div>
        <div class="epi-wrap">
          <table class="epi-tbl">
            <thead><tr>${ths}</tr></thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
      `;
    }

    el.innerHTML = `
      <div class="v2r-card-head">
        <span class="v2r-card-title">③ 认知迷雾矩阵 <span class="muted mono" style="font-weight:400">Epistemic Fog</span></span>
        <div style="display:flex;gap:4px">
          <span class="v2r-chip">事实 ${em.total_facts || 0}</span>
          <span class="v2r-chip gold">戏剧反讽 ${em.irony_facts || 0}</span>
        </div>
      </div>
      <div class="v2r-card-body">${bodyHtml}</div>
      <div class="v2r-foot">
        <span>${escHtml(povDiag)}</span>
        <span class="mono">迷雾/偏差格 ${em.asymmetry_cells || 0}</span>
      </div>
    `;

    el.querySelectorAll('[data-epi-actor]').forEach((node) => {
      node.addEventListener('click', () => {
        const ac = node.getAttribute('data-epi-actor') || null;
        this.selectedEpistemicActor = this.selectedEpistemicActor === ac ? null : ac;
        this._renderRadarEpistemic(v2);
      });
    });
  }

  _renderRadarEventDag(v2) {
    const el = this.els.radarDag;
    if (!el) return;
    const dag = v2.event_dag || {};
    const nodes = dag.nodes || [];
    const edges = dag.edges || [];

    const typeColors = {
      ENTITY_UPSERT: '#62b6ff', ENTITY_MOVE: '#62b6ff', ENTITY_DIE: '#f26d7d',
      RESOURCE_DELTA: '#e6b35c', POWER_SET: '#e6b35c',
      FACT_ASSERT: '#b08aff', BELIEF_SET: '#9b74e8', READER_LEARN: '#b08aff',
      FORESHADOW_PLANT: '#3ad098', FORESHADOW_ECHO: '#3ad098', FORESHADOW_PAYOFF: '#3ad098',
      FACTION_UPSERT: '#f26d7d', OFFSCREEN_TICK: '#f26d7d',
    };

    let bodyHtml = '<div class="empty-hint">暂无事件流 DAG（提交世界内核事件后可点击任意节点实时高亮上游成因、下游改纲波及半径与 3D 书架联动）。</div>';
    if (nodes.length) {
      // 按 (tick, volume, chapter) 分列布局
      const colKeys = [];
      const colMap = new Map();
      nodes.forEach((n) => {
        const ck = `T${n.tick}:V${n.volume}C${n.chapter}`;
        if (!colMap.has(ck)) {
          colMap.set(ck, []);
          colKeys.push(ck);
        }
        colMap.get(ck).push(n);
      });

      const nodeW = 104, nodeH = 34, colGap = 34, rowGap = 12, padX = 14, padY = 22;
      const maxRows = Math.max(...Array.from(colMap.values()).map((arr) => arr.length), 1);
      const svgW = Math.max(420, padX * 2 + colKeys.length * nodeW + Math.max(0, colKeys.length - 1) * colGap);
      const svgH = Math.max(118, padY + maxRows * (nodeH + rowGap) + 12);

      const pos = new Map();
      let colHeads = '';
      colKeys.forEach((ck, ci) => {
        const arr = colMap.get(ck);
        const x = padX + ci * (nodeW + colGap);
        const first = arr[0];
        const hdr = first.chapter > 0 ? `V${first.volume}·Ch${first.chapter} (T${first.tick})` : `Genesis (T${first.tick})`;
        colHeads += `<text x="${(x + nodeW / 2).toFixed(1)}" y="13" text-anchor="middle" font-size="9" fill="#8898b2" class="mono">${escHtml(hdr)}</text>`;
        arr.forEach((n, ri) => {
          const y = padY + ri * (nodeH + rowGap);
          pos.set(n.id, { x, y, cx: x + nodeW / 2, cy: y + nodeH / 2, node: n });
        });
      });

      const selNode = this.selectedDagEventId ? nodes.find((n) => n.id === this.selectedDagEventId) : null;
      const upSet = new Set(selNode ? (selNode.upstream_ids || []) : []);
      const downSet = new Set(selNode ? (selNode.downstream_ids || []) : []);

      const edgeHtml = edges.map((e) => {
        const p1 = pos.get(e.from);
        const p2 = pos.get(e.to);
        if (!p1 || !p2) return '';
        let x1 = p1.x + nodeW, y1 = p1.cy, x2 = p2.x, y2 = p2.cy;
        let pathD;
        if (Math.abs(p1.x - p2.x) < 2) {
          // 同列纵向弧线
          x1 = p1.x + nodeW; y1 = p1.cy; x2 = p2.x + nodeW; y2 = p2.cy;
          pathD = `M ${x1} ${y1} C ${x1 + 20} ${y1}, ${x2 + 20} ${y2}, ${x2} ${y2}`;
        } else {
          const mx = (x1 + x2) / 2;
          pathD = `M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`;
        }
        let cls = 'dag-edge' + (e.kind === 'dataflow' ? ' df' : '');
        let mk = 'dagArr';
        if (selNode) {
          const isDownEdge = (e.from === selNode.id || downSet.has(e.from)) && downSet.has(e.to);
          const isUpEdge = upSet.has(e.from) && (e.to === selNode.id || upSet.has(e.to));
          if (isDownEdge) { cls += ' down'; mk = 'dagArrDown'; }
          else if (isUpEdge) { cls += ' up'; mk = 'dagArrUp'; }
          else { cls += ' dim'; }
        }
        return `<path class="${cls}" d="${pathD}" marker-end="url(#${mk})"/>`;
      }).join('');

      const nodeHtml = nodes.map((n) => {
        const p = pos.get(n.id);
        if (!p) return '';
        const baseCol = typeColors[n.type] || '#62b6ff';
        const isAnchor = selNode && selNode.id === n.id;
        const isUp = selNode && upSet.has(n.id);
        const isDown = selNode && downSet.has(n.id);
        const isDim = selNode && !isAnchor && !isUp && !isDown;
        const stroke = isAnchor ? '#f5c851' : (isDown ? '#f26d7d' : (isUp ? '#49d2d8' : baseCol));
        const fill = isAnchor ? 'rgba(245,200,81,0.22)' : (isDown ? 'rgba(242,109,125,0.20)' : (isUp ? 'rgba(73,210,216,0.18)' : 'rgba(13,19,34,0.88)'));
        const shortSum = (n.summary || n.type).slice(0, 12);
        return `
          <g class="dag-node ${isDim ? 'dim' : ''}" data-dag-id="${escHtml(n.id)}" transform="translate(${p.x},${p.y})">
            <rect width="${nodeW}" height="${nodeH}" rx="7" fill="${fill}" stroke="${stroke}" stroke-width="${isAnchor || isDown || isUp ? 2 : 1.1}"/>
            <text x="7" y="13" font-size="9.5" font-weight="700" fill="${stroke}" class="mono">${escHtml(n.id)} · ${escHtml(n.type.slice(0, 6))}</text>
            <text x="7" y="26" font-size="9" fill="#cbd5e1">${escHtml(shortSum)}</text>
            <title>${escHtml(n.id)} [V${n.volume}·Ch${n.chapter} T${n.tick}] ${escHtml(n.type)}：${escHtml(n.summary)}</title>
          </g>`;
      }).join('');

      let inspHtml = `<div class="dag-inspector"><span class="muted">点击上方任意事件节点，即时计算改纲蝴蝶效应波及半径，并在 3D 像素编辑部与整体进度条同步高亮波及卷章。</span></div>`;
      if (selNode) {
        const pct = Math.round((selNode.blast_radius_ratio || 0) * 100);
        const affChips = (selNode.affected_chapters || []).map((c) =>
          `<button class="v2r-chip warn btn" data-dag-vol="${c.volume}">波及 V${c.volume}·Ch${c.chapter}</button>`
        ).join('') || '<span class="v2r-chip ok">零下游章节波及</span>';
        const safeChips = Array.isArray(selNode.safe_chapters)
          ? selNode.safe_chapters.map((c) => `<span class="v2r-chip ok">安全免动 V${c.volume}·Ch${c.chapter}</span>`).join('')
          : (typeof selNode.safe_count === 'number' && selNode.safe_count > 0
              ? `<span class="v2r-chip ok">安全免动 ${selNode.safe_count} 章</span>`
              : '');
        inspHtml = `
          <div class="dag-inspector">
            <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap">
              <span><b class="mono" style="color:var(--accent)">${escHtml(selNode.id)}</b> ${escHtml(selNode.summary)}</span>
              <span class="v2r-chip ${pct > 50 ? 'warn' : 'gold'} mono">波及半径 ${pct}%（上游 ${(selNode.upstream_ids || []).length} / 下游 ${(selNode.downstream_ids || []).length}）</span>
            </div>
            <div class="dag-ch-chips">${affChips}${safeChips}</div>
          </div>`;
      }

      bodyHtml = `
        <div class="dag-scroll">
          <svg width="${svgW}" height="${svgH}" viewBox="0 0 ${svgW} ${svgH}" style="display:block">
            <defs>
              <marker id="dagArr" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto"><path d="M 0 1 L 10 5 L 0 9 z" fill="rgba(148,168,206,0.55)"/></marker>
              <marker id="dagArrUp" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto"><path d="M 0 1 L 10 5 L 0 9 z" fill="#49d2d8"/></marker>
              <marker id="dagArrDown" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="5" markerHeight="5" orient="auto"><path d="M 0 1 L 10 5 L 0 9 z" fill="#f26d7d"/></marker>
            </defs>
            ${colHeads}
            ${edgeHtml}
            ${nodeHtml}
          </svg>
        </div>
        ${inspHtml}
      `;
    }

    el.innerHTML = `
      <div class="v2r-card-head">
        <span class="v2r-card-title">④ Event DAG 因果高亮 <span class="muted mono" style="font-weight:400">Causal Blast Radius</span></span>
        <div style="display:flex;gap:4px;align-items:center">
          <span class="v2r-chip mono">${dag.total_events || 0} 节点 · ${edges.length} 因果边</span>
          ${this.selectedDagEventId ? '<button id="dag-clear-btn" class="v2r-chip btn">清除高亮</button>' : ''}
        </div>
      </div>
      <div class="v2r-card-body">${bodyHtml}</div>
    `;

    el.querySelectorAll('.dag-node').forEach((node) => {
      node.addEventListener('click', () => this._selectDagEvent(node.getAttribute('data-dag-id')));
    });
    const clrBtn = el.querySelector('#dag-clear-btn');
    if (clrBtn) clrBtn.addEventListener('click', () => this._selectDagEvent(this.selectedDagEventId));
    el.querySelectorAll('[data-dag-vol]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const vn = Number(btn.getAttribute('data-dag-vol') || 1);
        if (vn && this.stage) {
          this.selectedVol = vn;
          this.stage.focusShelf(vn);
          this._renderVolumePills();
        }
      });
    });
  }

  // ---------- Immersive Book-Like Chapter Reader ----------
  _loadReaderPrefs() {
    try {
      const raw = localStorage.getItem('nf_reader_prefs_v1');
      if (!raw) return;
      const p = JSON.parse(raw);
      if (['paper', 'sepia', 'sage', 'night'].includes(p.theme)) this.readerTheme = p.theme;
      if (['scroll', 'page'].includes(p.mode)) this.readerMode = p.mode;
      if (['serif', 'sans'].includes(p.font)) this.readerFont = p.font;
      if (Number.isFinite(Number(p.fontSize))) {
        this.readerFontSize = Math.min(26, Math.max(14, Number(p.fontSize)));
      }
    } catch (_) {}
  }

  _saveReaderPrefs() {
    try {
      localStorage.setItem('nf_reader_prefs_v1', JSON.stringify({
        theme: this.readerTheme,
        mode: this.readerMode,
        font: this.readerFont,
        fontSize: this.readerFontSize,
      }));
    } catch (_) {}
  }

  _applyReaderPrefs() {
    const m = this.els.brModal;
    if (!m) return;
    m.dataset.brTheme = this.readerTheme;
    m.dataset.brMode = this.readerMode;
    m.dataset.brFont = this.readerFont;
    m.style.setProperty('--br-font-size', `${this.readerFontSize}px`);
    if (this.els.brFontVal) this.els.brFontVal.textContent = String(this.readerFontSize);
    if (this.els.brBtnFont) this.els.brBtnFont.textContent = this.readerFont === 'serif' ? '宋体' : '黑体';
    if (this.els.brModeScroll) this.els.brModeScroll.classList.toggle('active', this.readerMode === 'scroll');
    if (this.els.brModePage) this.els.brModePage.classList.toggle('active', this.readerMode === 'page');
    this.els.brSwatches.forEach((sw) => {
      sw.classList.toggle('active', sw.dataset.brTheme === this.readerTheme);
    });
  }

  _bindReaderControls() {
    const m = this.els.brModal;
    if (!m) return;

    const toggleToc = (open) => {
      this.readerTocOpen = typeof open === 'boolean' ? open : !this.readerTocOpen;
      if (this.els.brToc) {
        this.els.brToc.classList.toggle('open', this.readerTocOpen);
        this.els.brToc.setAttribute('aria-hidden', this.readerTocOpen ? 'false' : 'true');
      }
      if (this.els.brBtnToc) this.els.brBtnToc.classList.toggle('active', this.readerTocOpen);
      if (this.readerTocOpen) {
        this._renderReaderToc();
        const act = this.els.brTocList && this.els.brTocList.querySelector('.br-toc-item.active');
        if (act && act.scrollIntoView) act.scrollIntoView({ block: 'center' });
      }
    };

    if (this.els.brBtnToc) this.els.brBtnToc.addEventListener('click', () => toggleToc());
    if (this.els.brTocClose) this.els.brTocClose.addEventListener('click', () => toggleToc(false));
    if (this.els.brBtnClose) this.els.brBtnClose.addEventListener('click', () => this.closeChapterReader());
    m.addEventListener('click', (e) => {
      if (e.target === m) this.closeChapterReader();
    });

    const setMode = (mode) => {
      if (this.readerMode === mode) return;
      this.readerMode = mode;
      this._saveReaderPrefs();
      this._applyReaderPrefs();
      if (this.readerOpen && this.readerData) this._renderReaderView();
    };
    if (this.els.brModeScroll) this.els.brModeScroll.addEventListener('click', () => setMode('scroll'));
    if (this.els.brModePage) this.els.brModePage.addEventListener('click', () => setMode('page'));

    const stepFont = (delta) => {
      const next = Math.min(26, Math.max(14, this.readerFontSize + delta));
      if (next === this.readerFontSize) return;
      this.readerFontSize = next;
      this._saveReaderPrefs();
      this._applyReaderPrefs();
      if (this.readerOpen && this.readerData && this.readerMode === 'page') {
        this._renderReaderView(true);
      }
    };
    if (this.els.brFontDec) this.els.brFontDec.addEventListener('click', () => stepFont(-2));
    if (this.els.brFontInc) this.els.brFontInc.addEventListener('click', () => stepFont(2));

    if (this.els.brBtnFont) {
      this.els.brBtnFont.addEventListener('click', () => {
        this.readerFont = this.readerFont === 'serif' ? 'sans' : 'serif';
        this._saveReaderPrefs();
        this._applyReaderPrefs();
        if (this.readerOpen && this.readerData && this.readerMode === 'page') {
          this._renderReaderView(true);
        }
      });
    }

    this.els.brSwatches.forEach((sw) => {
      sw.addEventListener('click', () => {
        this.readerTheme = sw.dataset.brTheme || 'paper';
        this._saveReaderPrefs();
        this._applyReaderPrefs();
      });
    });

    if (this.els.brPrevCh) {
      this.els.brPrevCh.addEventListener('click', () => {
        const adj = this._findAdjacentChapters();
        if (adj.prev) this.openChapterReader(adj.prev.volume, adj.prev.chapter);
      });
    }
    if (this.els.brNextCh) {
      this.els.brNextCh.addEventListener('click', () => {
        const adj = this._findAdjacentChapters();
        if (adj.next) this.openChapterReader(adj.next.volume, adj.next.chapter);
      });
    }
    if (this.els.brPagePrevZone) {
      this.els.brPagePrevZone.addEventListener('click', () => this._turnReaderPage(-1));
    }
    if (this.els.brPageNextZone) {
      this.els.brPageNextZone.addEventListener('click', () => this._turnReaderPage(1));
    }

    if (this.els.brViewport) {
      this.els.brViewport.addEventListener('scroll', () => {
        if (this.readerOpen && this.readerMode === 'scroll') {
          this._updateReaderScrollProgress();
        }
      }, { passive: true });

      this.els.brViewport.addEventListener('wheel', (e) => {
        if (!this.readerOpen || this.readerMode !== 'page') return;
        const now = Date.now();
        if (now - this._readerWheelLock < 240) return;
        if (Math.abs(e.deltaY) < 12) return;
        e.preventDefault();
        this._readerWheelLock = now;
        this._turnReaderPage(e.deltaY > 0 ? 1 : -1);
      }, { passive: false });
    }

    window.addEventListener('resize', () => {
      if (this.readerOpen && this.readerMode === 'page' && this.readerData) {
        this._renderReaderView(true);
      }
    });

    window.addEventListener('keydown', (e) => {
      if (!this.readerOpen) return;
      if (e.key === 'Escape') {
        if (this.readerTocOpen) toggleToc(false);
        else this.closeChapterReader();
        return;
      }
      if (e.key === '[') {
        const adj = this._findAdjacentChapters();
        if (adj.prev) this.openChapterReader(adj.prev.volume, adj.prev.chapter);
        return;
      }
      if (e.key === ']') {
        const adj = this._findAdjacentChapters();
        if (adj.next) this.openChapterReader(adj.next.volume, adj.next.chapter);
        return;
      }
      if (this.readerMode === 'page') {
        if (e.key === 'ArrowRight' || e.key === 'PageDown' || e.key === ' ') {
          e.preventDefault();
          this._turnReaderPage(1);
        } else if (e.key === 'ArrowLeft' || e.key === 'PageUp') {
          e.preventDefault();
          this._turnReaderPage(-1);
        }
      } else {
        if (e.key === 'ArrowLeft') {
          const adj = this._findAdjacentChapters();
          if (adj.prev) this.openChapterReader(adj.prev.volume, adj.prev.chapter);
        } else if (e.key === 'ArrowRight') {
          const adj = this._findAdjacentChapters();
          if (adj.next) this.openChapterReader(adj.next.volume, adj.next.chapter);
        }
      }
    });
  }

  _getFlatChapterList() {
    const out = [];
    const vols = (this.state && this.state.volumes) || [];
    for (const v of vols) {
      for (const c of (v.chapters || [])) {
        out.push({
          volume: Number(v.volume),
          volumeLabel: v.label || `第${v.volume}卷`,
          chapter: Number(c.ch),
          title: c.title || `第${c.ch}章`,
          chars: Number(c.chars || 0),
          status: c.status || 'pending',
        });
      }
    }
    return out;
  }

  _findAdjacentChapters() {
    if (!this.readerCurrent) return { prev: null, next: null, index: -1, total: 0 };
    const flat = this._getFlatChapterList();
    const idx = flat.findIndex(
      (x) => x.volume === Number(this.readerCurrent.volume) && x.chapter === Number(this.readerCurrent.chapter)
    );
    return {
      prev: idx > 0 ? flat[idx - 1] : null,
      next: idx >= 0 && idx + 1 < flat.length ? flat[idx + 1] : null,
      index: idx,
      total: flat.length,
    };
  }

  async _fetchChapterProse(volume, chapter) {
    const vols = (this.state && this.state.volumes) || [];
    const vObj = vols.find((x) => Number(x.volume) === Number(volume));
    const cObj = vObj && (vObj.chapters || []).find((x) => Number(x.ch) === Number(chapter));
    const cacheKey = `v${volume}-c${chapter}-${cObj ? cObj.chars || 0 : 0}`;
    if (this.readerCache.has(cacheKey)) {
      return this.readerCache.get(cacheKey);
    }
    // 失败兜底所需的卷/章上下文（供 _buildChapterHeaderHtml 与页脚渲染，避免出现「第undefined卷」）
    const bookTitle = ((this.state && this.state.book) || {}).title || '未命名长篇';
    const volLabel = (vObj && vObj.label) || `第${volume}卷`;
    const chTitle = (cObj && cObj.title) || `第${chapter}章`;

    if (this.mcpApp) {
      try {
        // full:true：阅读器 UI 需要整章正文（MCP 服务端默认仅回元信息+前 10 段预览，防普通宿主把正文拉进对话）
        const args = { volume: Number(volume), chapter: Number(chapter), full: true };
        if (this.mcpProject) args.project = this.mcpProject;
        const res = await this.mcpApp.callServerTool({ name: 'get_chapter_prose', arguments: args });
        const sc = res && res.structuredContent;
        if (sc) {
          this.readerCache.set(cacheKey, sc);
          return sc;
        }
      } catch (err) {
        return {
          ok: false,
          volume: Number(volume),
          volume_label: volLabel,
          chapter: Number(chapter),
          title: chTitle,
          book_title: bookTitle,
          chars: 0,
          paragraphs: [],
          missing: true,
          message: `通过 MCP 读取正文失败：${err && err.message ? err.message : err}`,
        };
      }
    }

    const isHttp = location.protocol === 'http:' || location.protocol === 'https:';
    if (isHttp && (location.hostname === '127.0.0.1' || location.hostname === 'localhost')) {
      try {
        const r = await fetch(`/api/chapter?volume=${encodeURIComponent(volume)}&chapter=${encodeURIComponent(chapter)}`, { cache: 'no-store' });
        if (r.ok) {
          const data = await r.json();
          this.readerCache.set(cacheKey, data);
          return data;
        }
      } catch (err) {
        return {
          ok: false,
          volume: Number(volume),
          volume_label: volLabel,
          chapter: Number(chapter),
          title: chTitle,
          book_title: bookTitle,
          chars: 0,
          paragraphs: [],
          missing: true,
          message: `本地服务读取正文失败：${err && err.message ? err.message : err}`,
        };
      }
    }

    if (this.state && this.state.demo_mode) {
      return {
        ok: true,
        demo_mode: true,
        volume: Number(volume),
        volume_label: volLabel,
        chapter: Number(chapter),
        title: chTitle,
        book_title: bookTitle,
        chars: 218,
        paragraphs: [
          `（当前处于演示预览模式，以下为 ${volLabel} · 第 ${chapter} 章的书卷阅读示例。）`,
          '暮色沉入檐角，案头的铜灯芯轻轻爆出一粒细小的灯花。纸页翻动时带着陈年松烟的气息，墨迹在暖黄的灯晕里显得格外沉静。',
          '“把这一卷的旧档都调出来。”他指节轻叩桌面，声音不高，却让整间书房骤然安静下来，“凡是经手过的字句，总得留痕。”',
          '---',
          '在真实 Novel Forge 项目中（通过 Antigravity 工坊面板或本地实时服务打开），点击书架中的任意章节即可直接读取磁盘上的最新正文。',
        ],
        missing: false,
        message: '',
      };
    }

    return {
      ok: false,
      volume: Number(volume),
      volume_label: volLabel,
      chapter: Number(chapter),
      title: chTitle,
      book_title: bookTitle,
      chars: 0,
      paragraphs: [],
      missing: true,
      message: '当前为离线静态 HTML 快照，无法直接读取本地章节文件。请在 Antigravity 工坊面板中打开，或使用本地实时服务（--serve）查看正文。',
    };
  }

  async openChapterReader(volume, chapter, startAtEnd = false) {
    const m = this.els.brModal;
    if (!m) return;
    const vn = Number(volume);
    const cn = Number(chapter);
    this.readerOpen = true;
    this.readerCurrent = { volume: vn, chapter: cn };
    this.readerPageIdx = 0;
    m.classList.add('open');
    m.setAttribute('aria-hidden', 'false');

    // Sync selectedChapter in dashboard state
    const vols = (this.state && this.state.volumes) || [];
    const vObj = vols.find((x) => Number(x.volume) === vn);
    const cObj = vObj && (vObj.chapters || []).find((x) => Number(x.ch) === cn);
    if (vObj && cObj) {
      this.selectedChapter = { key: `v${vn}-c${cn}`, volume: vn, volumeLabel: vObj.label, chapter: cObj };
      this._renderOverall();
    }

    const bookTitle = ((this.state && this.state.book) || {}).title || '未命名长篇';
    const volLabel = (vObj && vObj.label) || `第${vn}卷`;
    if (this.els.brCrumb) this.els.brCrumb.textContent = `《${bookTitle}》 · ${volLabel}`;
    if (this.els.brRhLeft) this.els.brRhLeft.textContent = `《${bookTitle}》`;
    if (this.els.brRhRight) this.els.brRhRight.textContent = `${volLabel} · 第 ${cn} 章`;
    if (this.els.brContent) this.els.brContent.innerHTML = '<div class="br-loading">正在展开书页…</div>';
    if (this.els.brProgressFill) this.els.brProgressFill.style.width = '0%';
    if (this.readerTocOpen) this._renderReaderToc();

    const seq = ++this.readerReqSeq;
    const data = await this._fetchChapterProse(vn, cn);
    if (seq !== this.readerReqSeq || !this.readerOpen) return;

    this.readerData = data;
    this._renderReaderView(false, startAtEnd);
  }

  closeChapterReader() {
    const m = this.els.brModal;
    if (!m) return;
    this.readerOpen = false;
    this.readerTocOpen = false;
    m.classList.remove('open');
    m.setAttribute('aria-hidden', 'true');
    if (this.els.brToc) {
      this.els.brToc.classList.remove('open');
      this.els.brToc.setAttribute('aria-hidden', 'true');
    }
    if (this.els.brBtnToc) this.els.brBtnToc.classList.remove('active');
  }

  _renderReaderToc() {
    const el = this.els.brTocList;
    if (!el || !this.state) return;
    const vols = this.state.volumes || [];
    const curV = this.readerCurrent ? Number(this.readerCurrent.volume) : 0;
    const curC = this.readerCurrent ? Number(this.readerCurrent.chapter) : 0;

    el.innerHTML = vols.map((v) => {
      const items = (v.chapters || []).map((c) => {
        const isAct = Number(v.volume) === curV && Number(c.ch) === curC;
        const dotCls = c.status === 'done' ? 'c-ok' : ACTIVE_STATUSES.has(c.status) ? 'c-act' : c.status === 'warning' ? 'c-warn' : 'c-pend';
        const isEmpty = !c.chars && c.status === 'pending';
        return `
          <button class="br-toc-item${isAct ? ' active' : ''}${isEmpty ? ' empty' : ''}" data-v="${v.volume}" data-c="${c.ch}">
            <i class="pi-dot ${dotCls}"></i>
            <span class="mono muted" style="font-size:11px;flex-shrink:0">${String(c.ch).padStart(2, '0')}</span>
            <span class="br-toc-title">${escHtml(c.title || `第${c.ch}章`)}</span>
            <span class="mono muted" style="font-size:10px;flex-shrink:0">${c.chars ? fmtCompact(c.chars) : '待写'}</span>
          </button>`;
      }).join('');
      return `<div class="br-toc-vol">${escHtml(v.label || `第${v.volume}卷`)} (${v.completed || 0}/${v.planned || 0})</div>${items}`;
    }).join('');

    el.querySelectorAll('.br-toc-item').forEach((btn) => {
      btn.addEventListener('click', () => {
        const vn = Number(btn.dataset.v);
        const cn = Number(btn.dataset.c);
        this.readerTocOpen = false;
        if (this.els.brToc) {
          this.els.brToc.classList.remove('open');
          this.els.brToc.setAttribute('aria-hidden', 'true');
        }
        if (this.els.brBtnToc) this.els.brBtnToc.classList.remove('active');
        this.openChapterReader(vn, cn);
      });
    });
  }

  _buildChapterHeaderHtml(d) {
    const mins = Math.max(1, Math.round((d.chars || 0) / 500));
    const meta = d.chars ? `${fmtNum(d.chars)} 字 · 约 ${mins} 分钟阅读` : '';
    return `
      <header class="br-ch-head">
        <div class="br-ch-kicker">${escHtml(d.volume_label || `第${d.volume}卷`)} · 第 ${d.chapter} 章</div>
        <h2 class="br-ch-title">${escHtml(d.title || `第${d.chapter}章`)}</h2>
        ${meta ? `<div class="br-ch-meta mono">${escHtml(meta)}</div>` : ''}
      </header>`;
  }

  _buildParaHtml(p) {
    if (p === '---') return '<div class="br-divider">✦ &nbsp; ✦ &nbsp; ✦</div>';
    if (p.startsWith('## ')) return `<h3 class="br-subhead">${escHtml(p.slice(3))}</h3>`;
    return `<p class="br-p">${escHtml(p)}</p>`;
  }

  _renderReaderView(preserveRatio = false, startAtEnd = false) {
    const d = this.readerData;
    if (!d || !this.els.brContent) return;
    const adj = this._findAdjacentChapters();

    if (this.els.brCrumb) this.els.brCrumb.textContent = `《${d.book_title || '未命名长篇'}》 · ${d.volume_label || `第${d.volume}卷`}`;
    if (this.els.brRhLeft) this.els.brRhLeft.textContent = `《${d.book_title || '未命名长篇'}》`;
    if (this.els.brRhRight) this.els.brRhRight.textContent = `${d.volume_label || `第${d.volume}卷`} · 第 ${d.chapter} 章`;
    if (this.els.brPrevCh) this.els.brPrevCh.disabled = !adj.prev;
    if (this.els.brNextCh) this.els.brNextCh.disabled = !adj.next;

    if (d.missing || !(d.paragraphs && d.paragraphs.length)) {
      this.readerPages = [];
      this.els.brContent.innerHTML = `
        ${this._buildChapterHeaderHtml(d)}
        <div class="br-empty">${escHtml(d.message || '本章暂无正文内容。')}</div>
      `;
      if (this.els.brRfLeft) this.els.brRfLeft.textContent = `第 ${d.chapter} 章`;
      if (this.els.brRfRight) this.els.brRfRight.textContent = '0%';
      if (this.els.brFootInfo) this.els.brFootInfo.textContent = `${d.volume_label || ''} · 第 ${d.chapter} 章 · 暂无正文`;
      if (this.els.brProgressFill) this.els.brProgressFill.style.width = '0%';
      return;
    }

    if (this.readerMode === 'page') {
      const oldRatio = preserveRatio && this.readerPages.length > 1
        ? this.readerPageIdx / (this.readerPages.length - 1)
        : 0;
      this._paginateReaderContent(d);
      if (startAtEnd) {
        this.readerPageIdx = Math.max(0, this.readerPages.length - 1);
      } else if (preserveRatio) {
        this.readerPageIdx = Math.min(this.readerPages.length - 1, Math.round(oldRatio * (this.readerPages.length - 1)));
      } else {
        this.readerPageIdx = 0;
      }
      this._renderReaderPage(0);
      return;
    }

    // Scroll book mode
    const endCardHtml = `
      <div class="br-end-card">
        <div class="br-end-label">— 本章完 —</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;justify-content:center">
          ${adj.prev ? `<button class="br-nav-btn" id="br-end-prev">← 上一章</button>` : ''}
          ${adj.next ? `<button class="br-nav-btn" id="br-end-next">继续阅读下一章 →</button>` : '<span class="muted" style="font-size:12px">已读至目录末章</span>'}
        </div>
      </div>`;

    this.els.brContent.innerHTML = this._buildChapterHeaderHtml(d)
      + d.paragraphs.map((p) => this._buildParaHtml(p)).join('')
      + endCardHtml;

    const endPrev = this.els.brContent.querySelector('#br-end-prev');
    const endNext = this.els.brContent.querySelector('#br-end-next');
    if (endPrev && adj.prev) endPrev.addEventListener('click', () => this.openChapterReader(adj.prev.volume, adj.prev.chapter));
    if (endNext && adj.next) endNext.addEventListener('click', () => this.openChapterReader(adj.next.volume, adj.next.chapter));

    if (this.els.brViewport) this.els.brViewport.scrollTop = 0;
    if (this.els.brRfLeft) this.els.brRfLeft.textContent = `${fmtNum(d.chars || 0)} 字`;
    if (this.els.brFootInfo) {
      const posTxt = adj.total ? `${adj.index + 1} / ${adj.total} 章` : `第 ${d.chapter} 章`;
      this.els.brFootInfo.textContent = `${posTxt} · ${fmtNum(d.chars || 0)} 字 · 书卷模式`;
    }
    this._updateReaderScrollProgress();
  }

  _paginateReaderContent(d) {
    const contentEl = this.els.brContent;
    if (!contentEl) return;
    const availH = Math.max(220, contentEl.clientHeight - 6);
    const width = Math.max(260, contentEl.clientWidth);

    // Offscreen measurement probe with identical typography & width
    const probe = document.createElement('div');
    probe.className = 'br-content';
    probe.style.cssText = `position:fixed;left:-9999px;top:0;visibility:hidden;pointer-events:none;width:${width}px;font-size:${this.readerFontSize}px;line-height:1.95;letter-spacing:0.03em;`;
    probe.style.fontFamily = this.readerFont === 'serif'
      ? '"Songti SC","STSong","Noto Serif SC","Source Han Serif SC","SimSun",Georgia,serif'
      : '"PingFang SC","Microsoft YaHei UI","Segoe UI",system-ui,sans-serif';
    document.body.appendChild(probe);

    const blocks = [this._buildChapterHeaderHtml(d), ...d.paragraphs.map((p) => this._buildParaHtml(p))];
    const pages = [];
    let curPage = [];

    for (const blk of blocks) {
      const wrap = document.createElement('div');
      wrap.innerHTML = blk;
      const node = wrap.firstElementChild;
      if (!node) continue;
      probe.appendChild(node);
      if (probe.scrollHeight > availH && curPage.length > 0) {
        probe.removeChild(node);
        pages.push(curPage);
        curPage = [blk];
        probe.innerHTML = '';
        probe.appendChild(node);
      } else {
        curPage.push(blk);
      }
    }
    if (curPage.length) pages.push(curPage);
    document.body.removeChild(probe);

    this.readerPages = pages.length ? pages : [[this._buildChapterHeaderHtml(d)]];
  }

  _renderReaderPage(dir = 0) {
    const d = this.readerData;
    if (!d || !this.els.brContent || !this.readerPages.length) return;
    const total = this.readerPages.length;
    const idx = Math.min(total - 1, Math.max(0, this.readerPageIdx));
    this.readerPageIdx = idx;
    const adj = this._findAdjacentChapters();

    let html = this.readerPages[idx].join('');
    if (idx === total - 1) {
      html += `
        <div class="br-end-card" style="margin-top:16px;padding:10px 12px">
          <div class="br-end-label">— 本章完 —</div>
          ${adj.next ? '<button class="br-nav-btn" id="br-page-end-next">翻至下一章 →</button>' : ''}
        </div>`;
    }
    this.els.brContent.classList.remove('turn-next', 'turn-prev');
    this.els.brContent.innerHTML = html;
    this.els.brContent.scrollTop = 0;
    if (dir !== 0) {
      void this.els.brContent.offsetWidth;
      this.els.brContent.classList.add(dir > 0 ? 'turn-next' : 'turn-prev');
    }

    const endNext = this.els.brContent.querySelector('#br-page-end-next');
    if (endNext && adj.next) {
      endNext.addEventListener('click', () => this.openChapterReader(adj.next.volume, adj.next.chapter));
    }

    const pct = Math.round(((idx + 1) / total) * 100);
    if (this.els.brProgressFill) this.els.brProgressFill.style.width = `${pct}%`;
    if (this.els.brRfLeft) this.els.brRfLeft.textContent = `${fmtNum(d.chars || 0)} 字`;
    if (this.els.brRfRight) this.els.brRfRight.textContent = `第 ${idx + 1} / ${total} 页`;
    if (this.els.brFootInfo) this.els.brFootInfo.textContent = `第 ${idx + 1} / ${total} 页 · ${pct}% · 翻页模式`;
  }

  _turnReaderPage(delta) {
    if (!this.readerOpen || this.readerMode !== 'page' || !this.readerPages.length) return;
    const nextIdx = this.readerPageIdx + delta;
    if (nextIdx >= 0 && nextIdx < this.readerPages.length) {
      this.readerPageIdx = nextIdx;
      this._renderReaderPage(delta);
      return;
    }
    const adj = this._findAdjacentChapters();
    if (nextIdx >= this.readerPages.length && adj.next) {
      this.openChapterReader(adj.next.volume, adj.next.chapter, false);
    } else if (nextIdx < 0 && adj.prev) {
      this.openChapterReader(adj.prev.volume, adj.prev.chapter, true);
    }
  }

  _updateReaderScrollProgress() {
    const vp = this.els.brViewport;
    if (!vp) return;
    const maxScroll = Math.max(0, vp.scrollHeight - vp.clientHeight);
    const pct = maxScroll > 0 ? Math.min(100, Math.round((vp.scrollTop / maxScroll) * 100)) : 100;
    if (this.els.brProgressFill) this.els.brProgressFill.style.width = `${pct}%`;
    if (this.els.brRfRight) this.els.brRfRight.textContent = `${pct}%`;
  }
}

function bootWorkshopUI() {
  if (!window.__WORKSHOP_UI__) {
    window.__WORKSHOP_UI__ = new WorkshopUI();
  }
}
if (document.readyState === 'loading') {
  window.addEventListener('DOMContentLoaded', bootWorkshopUI);
} else {
  bootWorkshopUI();
}

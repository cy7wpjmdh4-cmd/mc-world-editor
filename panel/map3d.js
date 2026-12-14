'use strict';
const cv = document.getElementById('cv');
const gl = cv.getContext('webgl2', { antialias: true, preserveDrawingBuffer: true });
const errBox = document.getElementById('err');
const statEl = document.getElementById('stat');
// 旧版写死 'moyu'。现在：URL ?world= 优先，其次面板里选过的世界，都没有则交给后端用默认世界
const WORLD = new URLSearchParams(location.search).get('world') || localStorage.getItem('mcpanel_world') || '';
const showErr = m => { errBox.textContent = String(m); };
if (!gl) showErr('这个浏览器不支持 WebGL2');

const VS = `#version 300 es
layout(location=0) in vec3 aPos;
layout(location=1) in vec2 aUV;
layout(location=2) in float aShade;
uniform mat4 uVP;
out vec2 vUV; out float vShade;
void main(){ vUV = aUV; vShade = aShade; gl_Position = uVP * vec4(aPos, 1.0); }`;
const FS = `#version 300 es
precision highp float;
in vec2 vUV; in float vShade;
uniform sampler2D uTex;
out vec4 o;
void main(){ vec4 c = texture(uTex, vUV); if (c.a < 0.1) discard; o = vec4(c.rgb * vShade, 1.0); }`;

function sh(type, src) {
  const s = gl.createShader(type);
  gl.shaderSource(s, src); gl.compileShader(s);
  if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) showErr(gl.getShaderInfoLog(s));
  return s;
}
const prog = gl.createProgram();
gl.attachShader(prog, sh(gl.VERTEX_SHADER, VS));
gl.attachShader(prog, sh(gl.FRAGMENT_SHADER, FS));
gl.linkProgram(prog);
if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) showErr(gl.getProgramInfoLog(prog));
gl.useProgram(prog);

const vao = gl.createVertexArray();
gl.bindVertexArray(vao);
const vbo = gl.createBuffer();
gl.bindBuffer(gl.ARRAY_BUFFER, vbo);
const STRIDE = 6 * 4;
gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 3, gl.FLOAT, false, STRIDE, 0);
gl.enableVertexAttribArray(1); gl.vertexAttribPointer(1, 2, gl.FLOAT, false, STRIDE, 12);
gl.enableVertexAttribArray(2); gl.vertexAttribPointer(2, 1, gl.FLOAT, false, STRIDE, 20);
const uVP = gl.getUniformLocation(prog, 'uVP');
const uTex = gl.getUniformLocation(prog, 'uTex');

let texReady = false, atlasTex = null, tiles = {};
let atlasSeq = 0;
async function loadAtlas(names) {
  const seq = ++atlasSeq;
  const j = await (await fetch('/api/map3d/atlas', {method:'POST', headers:{'Content-Type':'text/plain;charset=UTF-8'}, body: JSON.stringify({names})})).json();
  if (seq !== atlasSeq) return;
  tiles = j.tiles || {};
  const img = new Image();
  await new Promise(res => { img.onload = res; img.src = 'data:image/png;base64,' + j.png; });
  const t = gl.createTexture();
  atlasTex = t;
  gl.bindTexture(gl.TEXTURE_2D, t);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, img);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
  if (seq !== atlasSeq) return;
  texReady = true;
}

const chunks = new Map();
const KEY = (cx, cz) => cx + ',' + cz;
let Y0 = 0, NY = 64;

function b64u8(s) {
  const bin = atob(s), a = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) a[i] = bin.charCodeAt(i);
  return a;
}

let dirty = false, lastBuild = 0;
async function ensureRegion(cx0, cz0, cx1, cz1) {
  const jobs = [], names = new Set();
  for (let cz = cz0; cz <= cz1; cz++) {
    for (let cx = cx0; cx <= cx1; cx++) {
      const k = KEY(cx, cz) + ':' + Y0;
      if (chunks.has(k)) continue;
      jobs.push(fetch(`/api/map3d/vol?world=${WORLD}&cx=${cx}&cz=${cz}&y0=${Y0}&ny=${NY}`)
        .then(r => r.json()).then(j => {
          if (j.error) { showErr(j.error); return; }
          j.ids = b64u8(j.ids);
          const air = (j.names || []).indexOf('minecraft:air');
          j.air = air < 0 ? 0 : air;
          chunks.set(k, j);
          dirty = true;
          (j.names || []).forEach(n => n !== 'minecraft:air' && names.add(n));
        }).catch(e => showErr('chunk ' + k + ': ' + e.message)));
    }
  }
  await Promise.all(jobs);
  if (names.size) {
    const all = [...new Set([...Object.keys(tiles), ...names])];
    if (all.length !== Object.keys(tiles).length) await loadAtlas(all);
  }
  dirty = true;
}

function pushQ(out, a, b, c, d, uv, shade) {
  const u0 = uv[0], v0 = uv[1], u1 = uv[0] + uv[2], v1 = uv[1] + uv[3];
  const P = [a, b, c, d];
  const UV = [[u0,v0],[u1,v0],[u1,v1],[u0,v1]];
  for (const i of [0,1,2, 0,2,3]) {
    const p = P[i], t = UV[i];
    out.push(p[0], p[1], p[2], t[0], t[1], shade);
  }
}

function push(out, x0, y0, z0, x1, y1, z1, uv, shade) {
  const [u0, v0, uw, vh] = uv;
  const u1 = u0 + uw, v1 = v0 + vh;
  out.push(
    x0, y0, z0, u0, v0, shade, x1, y1, z0, u1, v0, shade, x1, y1, z1, u1, v1, shade,
    x0, y0, z0, u0, v0, shade, x1, y1, z1, u1, v1, shade, x0, y0, z1, u0, v1, shade);
}

let vcount = 0, hmax = -64;
function rebuild() {
  const out = [];
  const get = (cx, cz) => chunks.get(KEY(cx, cz) + ':' + Y0);
  for (const [k, c] of chunks) {
    if (c.y0 !== Y0) continue;
    const ids = c.ids, names = c.names, air = c.air;
    const bx = c.cx * 16, bz = c.cz * 16;
    for (let y = 0; y < NY; y++) {
      for (let z = 0; z < 16; z++) {
        for (let x = 0; x < 16; x++) {
          const id = ids[y * 256 + z * 16 + x];
          if (id === air) continue;
          const nm = names[id];
          const tl = tiles[nm];
          if (!tl) continue;
          const wy = Y0 + y;
          if (wy > hmax) hmax = wy;
          const wx = bx + x, wz = bz + z;
          const solid = (nx, ny2, nz) => {
            if (nx < 0 || nx > 15 || nz < 0 || nz > 15 || ny2 < 0 || ny2 >= NY) return true;
            return ids[ny2 * 256 + nz * 16 + nx] !== air;
          };
          const xn = wx + 1, zn = wz + 1, yn = wy + 1;
          if (!solid(x, y + 1, z)) pushQ(out, [wx,yn,wz],[xn,yn,wz],[xn,yn,zn],[wx,yn,zn], tl.top, 1.0);
          if (!solid(x, y - 1, z)) pushQ(out, [wx,wy,wz],[xn,wy,wz],[xn,wy,zn],[wx,wy,zn], tl.top, 0.55);
          if (!solid(x + 1, y, z)) pushQ(out, [xn,wy,wz],[xn,wy,zn],[xn,yn,zn],[xn,yn,wz], tl.side, 0.86);
          if (!solid(x - 1, y, z)) pushQ(out, [wx,wy,zn],[wx,wy,wz],[wx,yn,wz],[wx,yn,zn], tl.side, 0.72);
          if (!solid(x, y, z + 1)) pushQ(out, [wx,wy,zn],[xn,wy,zn],[xn,yn,zn],[wx,yn,zn], tl.side, 0.78);
          if (!solid(x, y, z - 1)) pushQ(out, [xn,wy,wz],[wx,wy,wz],[wx,yn,wz],[xn,yn,wz], tl.side, 0.68);
        }
      }
    }
  }
  const v = new Float32Array(out);
  gl.bindBuffer(gl.ARRAY_BUFFER, vbo);
  gl.bufferData(gl.ARRAY_BUFFER, v, gl.STATIC_DRAW);
  vcount = v.length / 6;
}

function persp(fovy, asp, near, far) {
  const f = 1 / Math.tan(fovy / 2), nf = 1 / (near - far);
  return new Float32Array([f / asp, 0, 0, 0, 0, f, 0, 0, 0, 0, (far + near) * nf, -1, 0, 0, 2 * far * near * nf, 0]);
}
function norm(v) { const l = Math.hypot(v[0], v[1], v[2]) || 1; return [v[0] / l, v[1] / l, v[2] / l]; }
function cross(a, b) { return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]; }
function lookAt(eye, ctr, up) {
  const z = norm([eye[0] - ctr[0], eye[1] - ctr[1], eye[2] - ctr[2]]);
  const x = norm(cross(up, z));
  const y = cross(z, x);
  return new Float32Array([x[0], y[0], z[0], 0, x[1], y[1], z[1], 0, x[2], y[2], z[2], 0,
    -(x[0] * eye[0] + x[1] * eye[1] + x[2] * eye[2]),
    -(y[0] * eye[0] + y[1] * eye[1] + y[2] * eye[2]),
    -(z[0] * eye[0] + z[1] * eye[1] + z[2] * eye[2]), 1]);
}
function mul(a, b) {
  const o = new Float32Array(16);
  for (let i = 0; i < 4; i++) for (let j = 0; j < 4; j++) {
    let s = 0;
    for (let kk = 0; kk < 4; kk++) s += a[kk * 4 + j] * b[i * 4 + kk];
    o[i * 4 + j] = s;
  }
  return o;
}

const cam = { tx: -11, ty: 0, tz: 1, yaw: 0.8, pitch: 0.9, dist: 200 };
const hy = document.getElementById('hy'), tgtEl = document.getElementById('tgt');

function draw() {
  const dpr = Math.min(devicePixelRatio || 1, 2);
  const w = cv.clientWidth, h = cv.clientHeight;
  if (cv.width !== (w * dpr | 0) || cv.height !== (h * dpr | 0)) { cv.width = w * dpr | 0; cv.height = h * dpr | 0; }
  gl.viewport(0, 0, cv.width, cv.height);
  gl.clearColor(0.055, 0.063, 0.078, 1);
  gl.enable(gl.DEPTH_TEST);
  gl.disable(gl.CULL_FACE);
  gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
  if (dirty && texReady && performance.now() - lastBuild > 250) {
    dirty = false; lastBuild = performance.now();
    try { rebuild(); } catch (e) { showErr('rebuild: ' + e.message); }
  }
  if (texReady && vcount) {
    const cp = Math.cos(cam.pitch), eye = [
      cam.tx + cam.dist * cp * Math.cos(cam.yaw),
      cam.ty + cam.dist * Math.sin(cam.pitch),
      cam.tz + cam.dist * cp * Math.sin(cam.yaw)];
    const P = persp(0.85, cv.width / Math.max(1, cv.height), 1, 4000);
    const V = lookAt(eye, [cam.tx, cam.ty, cam.tz], [0, 1, 0]);
    gl.useProgram(prog);
    gl.uniformMatrix4fv(uVP, false, mul(P, V));
    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, atlasTex);
    gl.uniform1i(uTex, 0);
    gl.bindVertexArray(vao);
    gl.drawArrays(gl.TRIANGLES, 0, vcount);
  }
  hy.textContent = cam.ty.toFixed(0);
  tgtEl.textContent = `${cam.tx.toFixed(0)}, ${cam.ty.toFixed(0)}, ${cam.tz.toFixed(0)}`;
  if (statEl) statEl.textContent = `Y${Y0} · chunks ${chunks.size} · 面 ${vcount} · 贴图 ${texReady ? 'ok' : '待'}`;
  requestAnimationFrame(draw);
}

let drag = null;
cv.addEventListener('contextmenu', e => e.preventDefault());
cv.addEventListener('pointerdown', e => {
  cv.setPointerCapture(e.pointerId);
  drag = { x: e.clientX, y: e.clientY, pan: e.button === 2 || e.shiftKey };
});
cv.addEventListener('pointerup', () => { drag = null; });
cv.addEventListener('pointermove', e => {
  if (!drag) return;
  const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
  drag.x = e.clientX; drag.y = e.clientY;
  if (drag.pan) {
    const s = cam.dist * 0.0016;
    const rx = Math.cos(cam.yaw), rz = Math.sin(cam.yaw);
    cam.tx -= (-rz * dx + rx * dy * 0.6) * s;
    cam.tz -= (rx * dx + rz * dy * 0.6) * s;
    scheduleRegion();
  } else {
    cam.yaw -= dx * 0.006;
    cam.pitch = Math.min(1.5, Math.max(0.05, cam.pitch + dy * 0.004));
  }
});
cv.addEventListener('wheel', e => {
  e.preventDefault();
  const before = cam.dist;
  cam.dist = Math.min(1500, Math.max(12, cam.dist * Math.exp(e.deltaY * 0.0012)));
  if (Math.abs(cam.dist - before) > 4) scheduleRegion();
}, { passive: false });

let regionTimer = null, lastKey = '';
function scheduleRegion() {
  clearTimeout(regionTimer);
  regionTimer = setTimeout(() => {
    const span = Math.min(7, Math.max(1, Math.round(cam.dist / 45)));
    const ccx = Math.floor(cam.tx / 16), ccz = Math.floor(cam.tz / 16);
    const k = span + ':' + ccx + ':' + ccz + ':' + Y0;
    if (k === lastKey) return;
    lastKey = k;
    ensureRegion(ccx - span, ccz - span, ccx + span, ccz + span);
  }, 100);
}

function setY(v) { Y0 = Math.round(v); chunks.clear(); lastKey = ''; dirty = true; scheduleRegion(); }
document.getElementById('bY0').onclick = () => { cam.ty = 0; setY(0); };
document.getElementById('bSurf').onclick = () => { const y = Math.max(-64, hmax - 12); cam.ty = y; setY(y); };
document.getElementById('bReset').onclick = () => {
  cam.tx = -11; cam.ty = 0; cam.tz = 1; cam.yaw = 0.8; cam.pitch = 0.9; cam.dist = 200;
  setY(0);
};
document.getElementById('bShot').onclick = async () => {
  const url = cv.toDataURL('image/png');
  const r = await fetch('/api/map3d/shot', { method: 'POST', body: url });
  const j = await r.json();
  if (statEl) statEl.textContent = '已保存 ' + (j.bytes || 0) + ' 字节';
};
scheduleRegion();
requestAnimationFrame(draw);

// URL 参数：?y=-60&autoshot=1&yaw=0.8&pitch=0.9&dist=200
(() => {
  const q = new URLSearchParams(location.search);
  if (q.has('y')) { const v = parseInt(q.get('y')); cam.ty = v; setY(v); }
  if (q.has('yaw')) cam.yaw = parseFloat(q.get('yaw'));
  if (q.has('pitch')) cam.pitch = parseFloat(q.get('pitch'));
  if (q.has('dist')) cam.dist = parseFloat(q.get('dist'));
  if (q.has('x')) cam.tx = parseFloat(q.get('x'));
  if (q.has('z')) cam.tz = parseFloat(q.get('z'));
  if (q.get('autoshot') === '1') {
    setTimeout(async () => {
      try {
        const url = cv.toDataURL('image/png');
        const r = await fetch('/api/map3d/shot', { method: 'POST', body: url });
        const j = await r.json();
        if (statEl) statEl.textContent = '已保存 ' + (j.bytes || 0) + ' 字节';
      } catch (e) { showErr('shot: ' + e.message); }
    }, 18000);
  }
})();

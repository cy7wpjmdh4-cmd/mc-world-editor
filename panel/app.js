// 面板前端：分块懒加载，已加载的图块不清零
const $ = s => document.querySelector(s);
const CW = 900, CH = 560;

let WORLD = localStorage.getItem('mcpanel_world') || '';   // 空 = 等 /api/worlds 返回后取第一个
let TILES = [];       // [{img, win:[x0,z0,x1,z1]}]
let VIEW = null;      // {cx, cz, z}
let MARKS = null;
let STRUCTS = null;
const KIND_COLOR = {'像素画':'#d9c04a','红石结构':'#c05a4a','房子':'#6fa8c9','立体雕塑':'#a97fc0','树/自然':'#5c7a52','马路':'#8a8a8a','其他':'#c9c2b0'};
let SEL = null, DST = null, DRAG = null;
let LOADING = 0;

window.onerror = (m, s, l) => { const e = $('#step'); if(e) e.textContent = 'JS 错误：' + m + ' @' + l; };

/* ---------- 环境 ---------- */
async function loadWorlds(){
  const d = await (await fetch('/api/worlds')).json();
  const sel = $('#worldSel');
  sel.innerHTML = '';
  // 记住的世界不在列表里（换了电脑 / 世界被删）时，退回第一个，而不是带着不存在的 id 去请求
  if(!d.worlds.some(w => w.id === WORLD)){
    WORLD = d.worlds.length ? d.worlds[0].id : '';
    localStorage.setItem('mcpanel_world', WORLD);
  }
  d.worlds.forEach(w=>{
    const o = document.createElement('option');
    o.value = w.id; o.textContent = w.label;
    if(w.id === WORLD) o.selected = true;
    sel.appendChild(o);
  });
  sel.onchange = ()=>{
    WORLD = sel.value; localStorage.setItem('mcpanel_world', WORLD);
    TILES = []; VIEW = null; MARKS = null; SEL = null; DST = null;
    poll(); loadOverview(); loadMarks();
  };
}

async function poll(){
  try{
    const s = await (await fetch('/api/state?world=' + WORLD)).json();
    const procs = s.procs || [], running = procs.length > 0;
    $('#proc').innerHTML = running
      ? '<span class="dot bad"></span>运行中 ' + procs.map(p=>p.name.replace('.exe','') + '#' + p.pid).join(', ')
      : '<span class="dot ok"></span>已退出';
    $('#lock').innerHTML = s.lock_free ? '<span class="dot ok"></span>' + s.lock_note
                                       : '<span class="dot bad"></span>' + s.lock_note;
    $('#files').textContent = s.db_files || 0;
    $('#mtime').textContent = s.db_mtime || '—';
    $('#world').textContent = s.world;
    if(!$('#worldInput').value) $('#worldInput').value = s.world;
    const ready = !running && s.lock_free;
    $('#envTag').textContent = ready ? '就绪' : '不可写';
    $('#envTag').className = 'tag ' + (ready ? 'on' : 'off');
    const b = $('#banner');
    if(running){ b.className = 'banner red'; $('#bTitle').textContent = 'Minecraft 正在运行 — 禁止部署';
      $('#bText').textContent = '游戏持有 db 句柄，写入会被内存数据覆盖。请先完全退出游戏。'; }
    else if(!s.lock_free){ b.className = 'banner red'; $('#bTitle').textContent = 'db 的 LOCK 仍被占用';
      $('#bText').textContent = '游戏可能没退干净。'; }
    else { b.className = 'banner safe'; $('#bTitle').textContent = '环境安全 — 可以执行';
      $('#bText').textContent = '进程已退出、LOCK 未占用；部署前会再复查一次。'; }
    const job = s.job || {};
    $('#btnRun').disabled = job.running || !ready;
    $('#step').textContent = job.step || '空闲';
    $('#pBar').style.width = (job.pct || 0) + '%';
    if(job.log && job.log.length) $('#log').textContent = job.log.join('\n');
  }catch(e){ const st = $('#step'); if(st) st.textContent = 'poll 错误: ' + e.message; }
}

/* ---------- 场景 ---------- */
const cvs = $('#map'), ctx = cvs.getContext('2d');
cvs.width = CW; cvs.height = CH;

function w2c(wx, wz){ return [(wx - VIEW.cx) * VIEW.z + CW / 2, (wz - VIEW.cz) * VIEW.z + CH / 2]; }
function c2w(cx, cy){ return [(cx - CW / 2) / VIEW.z + VIEW.cx, (cy - CH / 2) / VIEW.z + VIEW.cz]; }
function viewWin(){
  const a = c2w(0, 0), b = c2w(CW, CH);
  return [Math.floor(a[0]), Math.floor(a[1]), Math.ceil(b[0]), Math.ceil(b[1])];
}
function covers(t, w){
  return t.win[0] <= w[0] && t.win[1] <= w[1] && t.win[2] >= w[2] && t.win[3] >= w[3];
}
function mouseCanvas(ev){
  const r = cvs.getBoundingClientRect();
  return [(ev.clientX - r.left) * (CW / r.width), (ev.clientY - r.top) * (CH / r.height)];
}

function draw(){
  ctx.fillStyle = '#12161a';
  ctx.fillRect(0, 0, CW, CH);
  if(VIEW){
    ctx.imageSmoothingEnabled = false;
    // 只画与视野相交的图块
    for(const t of TILES){
      const [ax, ay] = w2c(t.win[0], t.win[1]);
      const dw = (t.win[2] - t.win[0] + 1) * VIEW.z;
      const dh = (t.win[3] - t.win[1] + 1) * VIEW.z;
      if(ax > CW || ay > CH || ax + dw < 0 || ay + dh < 0) continue;
      ctx.drawImage(t.img, ax, ay, dw, dh);
    }
  }
  drawBoxes();
  if(VIEW){
    $('#mapInfo').textContent = '中心 (' + Math.round(VIEW.cx) + ', ' + Math.round(VIEW.cz) +
      ')  · ' + VIEW.z.toFixed(2) + ' 像素/格 · 图块 ' + TILES.length + (LOADING ? ' · 载入中…' : '');
    const zi = $('#zoomInp');
    if(zi && document.activeElement !== zi) zi.value = VIEW.z.toFixed(2);
  }
}

function drawBoxes(){
  if(!VIEW) return;
  const box = (bb, stroke, fill, lw) => {
    const [x, y] = w2c(bb[0], bb[1]);
    const [x2, y2] = w2c(bb[2] + 1, bb[3] + 1);
    if(fill){ ctx.fillStyle = fill; ctx.fillRect(x, y, x2 - x, y2 - y); }
    if(stroke){ ctx.strokeStyle = stroke; ctx.lineWidth = lw || 2; ctx.strokeRect(x, y, x2 - x, y2 - y); }
  };
  if($('#chkStruct') && $('#chkStruct').checked && STRUCTS){
    STRUCTS.forEach(s => box(s.bbox, KIND_COLOR[s.kind] || '#999', null, 1.5));
  }
  ((MARKS && MARKS.reference) || []).forEach(r => box(r.bbox, 'rgba(235,235,230,.40)', null, 1));
  ((MARKS && MARKS.candidates) || []).forEach(r => box(r.bbox, '#8bc23b', 'rgba(140,200,60,.12)', 2));
  if(SEL){
    box(SEL.bbox, '#d6de4e', 'rgba(210,220,80,.14)', 3);
    if(DST){
      ctx.save(); ctx.setLineDash([7, 5]);
      box(DST, '#c9a86a', 'rgba(200,168,106,.12)', 3);
      ctx.restore();
    }
  }
}

async function fetchTile(win){
  const ymax = ($('#yMax').value || '320').trim();
  const lock = ($('#yView').value || '').trim();
  const ppb = Math.max(1, Math.min(4, Math.round(VIEW.z)));
  const url = '/api/mig/png?world=' + WORLD + '&ymax=' + ymax + '&y=' + (lock || 'top') + '&ppb=' + ppb +
              '&x0=' + win[0] + '&z0=' + win[1] + '&x1=' + win[2] + '&z1=' + win[3];
  LOADING++;
  try{
    const r = await fetch(url);
    if(!r.ok) return;
    const blob = await r.blob();
    const img = new Image();
    await new Promise((ok, bad) => { img.onload = ok; img.onerror = bad; img.src = URL.createObjectURL(blob); });
    TILES.push({img: img, win: win});
    if(TILES.length > 12) TILES.shift();
    draw();
  }catch(e){}
  finally{ LOADING--; }
}

// 保证视野内已加载；缺了就取一张覆盖视野（外扩 20%）
async function ensure(){
  if(!VIEW) return;
  const v = viewWin();
  if(TILES.some(t => covers(t, v))) return;
  const padX = Math.round((v[2] - v[0]) * 0.2), padZ = Math.round((v[3] - v[1]) * 0.2);
  const w = [v[0] - padX, v[1] - padZ, v[2] + padX, v[3] + padZ];
  await fetchTile(w);
}

async function loadOverview(){
  $('#mapInfo').textContent = '生成全景图…（范围越大首次越慢）';
  const ymax = ($('#yMax').value || '320').trim();
  const lock = ($('#yView').value || '').trim();
  try{
    const pad = ($('#padInp').value || '100').trim();
    const r = await fetch('/api/mig/overview?world=' + WORLD + '&ymax=' + ymax + '&pad=' + pad + '&y=' + (lock || 'top'));
    if(!r.ok){ const j = await r.json(); $('#mapInfo').textContent = '错误：' + (j.error || r.status); return; }
    const win = (r.headers.get('X-Window') || '').split(',').map(Number);
    const img = new Image();
    const blob = await r.blob();
    await new Promise((ok, bad) => { img.onload = ok; img.onerror = bad; img.src = URL.createObjectURL(blob); });
    TILES = [{img: img, win: win}];
    VIEW = {cx: (win[0] + win[2]) / 2, cz: (win[1] + win[3]) / 2,
            z: Math.max(0.4, Math.min(CW / (win[2] - win[0] + 1), CH / (win[3] - win[1] + 1)))};
    draw();
  }catch(e){ $('#mapInfo').textContent = '全景图失败：' + e.message; }
}

async function loadStructs(){
  try{
    const d = await (await fetch('/api/mig/structs?world=' + WORLD)).json();
    STRUCTS = d.items || [];
    if(STRUCTS.length){
      const c = {};
      STRUCTS.forEach(s => c[s.kind] = (c[s.kind] || 0) + 1);
      $('#legend').textContent += ' · 识别 ' + STRUCTS.length + ' 个（' +
        Object.entries(c).map(([k, v]) => k + ':' + v).join(' ') + '）';
    }
    drawBoxes();
  }catch(e){}
}

async function loadMarks(){
  try{
    $('#legend').textContent = '标记扫描中…';
    const d = await (await fetch('/api/mig/marks?world=' + WORLD)).json();
    if(d.error){ $('#legend').textContent = '错误：' + d.error; return; }
    MARKS = d;
    $('#legend').textContent = '白圈 ' + (d.reference || []).length + ' 个 · 绿候选 ' +
      (d.candidates || []).length + ' 个 · ' +
      Object.entries(d.marks || {}).map(([k, v]) => k + ':' + v).join('  ');
    renderCands(); loadStructs(); drawBoxes();
  }catch(e){ $('#legend').textContent = '标记扫描失败：' + e.message; }
}

function renderCands(){
  const box = $('#candList');
  const cs = (MARKS && MARKS.candidates) || [];
  if(!cs.length){
    box.innerHTML = '<div class="note">没有绿色标记闭环（绿混凝土 y=-61 + 正下方 y=-62 是 deny + 围成闭环）。</div>';
    return;
  }
  box.innerHTML = '';
  cs.forEach((c, i) => {
    const el = document.createElement('div');
    el.className = 'cand';
    el.innerHTML = '<span>#' + (i + 1) + ' <small>x[' + c.bbox[0] + '..' + c.bbox[2] +
                   '] z[' + c.bbox[1] + '..' + c.bbox[3] + ']</small></span><span>' + c.area + ' 格</span>';
    el.onclick = () => {
      SEL = c; DST = null;
      document.querySelectorAll('.cand').forEach(x => x.classList.remove('sel'));
      el.classList.add('sel');
      $('#srcBox').textContent = c.bbox.join(', ');
      $('#dstBox').textContent = '—';
      $('#delta').textContent = '—';
      $('#btnPreview').disabled = false;
      drawBoxes();
    };
    box.appendChild(el);
  });
}

/* ---------- 第三分区：结构 3D 审批 ---------- */
let SEL3 = null, YAW = 0;
let BOX = null;          // {x0,z0,x1,z1,y0,y1} 可微调的导出范围
const BOX_MIN = 1;       // 每边最少 1 格

function resetBox(it){
  BOX = {x0: it.bbox[0], z0: it.bbox[1], x1: it.bbox[2], z1: it.bbox[3],
         y0: Math.max(-64, it.y_min - 8), y1: it.y_top};
  showBox();
}

function showBox(){
  if(!BOX) return;
  $('#boxX').textContent = 'x ' + BOX.x0 + '..' + BOX.x1 + '  (' + (BOX.x1 - BOX.x0 + 1) + ')';
  $('#boxY').textContent = 'y ' + BOX.y0 + '..' + BOX.y1 + '  (' + (BOX.y1 - BOX.y0 + 1) + ')';
  $('#boxZ').textContent = 'z ' + BOX.z0 + '..' + BOX.z1 + '  (' + (BOX.z1 - BOX.z0 + 1) + ')';
}

function adjBox(axis, d){
  if(!BOX) return;
  // 负号向 -x/-y/-z 扩，正号向 +x/+y/+z 扩
  if(axis === 'x'){
    if(d < 0) BOX.x0 += d; else BOX.x1 += d;
  } else if(axis === 'z'){
    if(d < 0) BOX.z0 += d; else BOX.z1 += d;
  } else {
    if(d < 0) BOX.y0 = Math.max(-64, BOX.y0 + d); else BOX.y1 = Math.min(319, BOX.y1 + d);
  }
  showBox();
  load3d();
}

// 第三分区结构列表（分批 + 缩略图懒加载）
let SLIST = [], SHOWN = 0;
const PAGE = 300;

async function loadStructList(){
  const box = $('#sList');
  box.innerHTML = '<div class="note">载入识别结果…</div>';
  try{
    const d = await (await fetch('/api/mig/structs?world=' + WORLD)).json();
    const items = d.items || [];
    if(!items.length){ box.innerHTML = '<div class="note">' + (d.error || '没有识别结果') + '</div>'; return; }
    const order = ['房子','立体雕塑','像素画','红石结构','马路','其他','树/自然'];
    items.forEach((it, i) => it.i = i);
    items.sort((x, y) => order.indexOf(x.kind) - order.indexOf(y.kind) ||
                         (y.bbox[2]-y.bbox[0]) * (y.bbox[3]-y.bbox[1]) - (x.bbox[2]-x.bbox[0]) * (x.bbox[3]-x.bbox[1]));
    ALLITEMS = items;
    SLIST = items; SHOWN = 0;
    box.innerHTML = '';
    addPage();
  }catch(e){ box.innerHTML = '<div class="note">失败：' + e.message + '</div>'; }
}

function addPage(){
  const box = $('#sList');
  const old = $('#moreBtn'); if(old) old.remove();
  const slice = SLIST.slice(SHOWN, SHOWN + PAGE);
  slice.forEach(it => {
    const w = it.bbox[2]-it.bbox[0]+1, dd = it.bbox[3]-it.bbox[1]+1;
    const el = document.createElement('div');
    el.className = 'cand';
    el.style.cssText = 'display:flex; gap:6px; align-items:center';
    if(w * dd <= 2200){
      const im = document.createElement('img');
      im.loading = 'lazy';
      im.style.cssText = 'width:56px; height:42px; object-fit:contain; background:#171b1f; flex:0 0 56px';
      im.src = '/api/struct3d?world=' + WORLD + '&i=' + it.i + '&yaw=0&thumb=1';
      im.onerror = () => { im.style.visibility = 'hidden'; };
      el.appendChild(im);
    } else {
      const ph = document.createElement('div');
      ph.style.cssText = 'width:56px; height:42px; flex:0 0 56px; background:#171b1f; color:#6b7580; font-size:10px; display:flex; align-items:center; justify-content:center';
      ph.textContent = '大区域';
      el.appendChild(ph);
    }
    const txt = document.createElement('div');
    txt.style.cssText = 'flex:1; min-width:0';
    txt.innerHTML = '<div><b>' + it.kind + '</b> <small>x' + it.bbox[0] + ' z' + it.bbox[1] + '</small></div>' +
                    '<div class="note">' + w + '×' + dd + ' · y' + it.y_min + '..' + it.y_top + '</div>';
    el.appendChild(txt);
    el.onclick = () => pick3d(it, el);
    box.appendChild(el);
  });
  SHOWN += slice.length;
  if(SHOWN < SLIST.length){
    const btn = document.createElement('button');
    btn.id = 'moreBtn'; btn.type = 'button';
    btn.textContent = '加载更多（' + SHOWN + '/' + SLIST.length + '）';
    btn.style.cssText = 'width:100%; margin:6px 0';
    btn.onclick = () => addPage();
    box.appendChild(btn);
  } else {
    const t = document.createElement('div');
    t.className = 'note'; t.style.padding = '6px';
    t.textContent = '已全部显示（' + SLIST.length + ' 个）';
    box.appendChild(t);
  }
  $('#sInfo').textContent = '共 ' + SLIST.length + ' 个结构';
}

function pick3d(it, el){
  try{
    SEL3 = it; YAW = 0;
    if($('#sInfo')) $('#sInfo').textContent = '载入 ' + it.kind + ' …';
    resetBox(it);
    document.querySelectorAll('#sList .cand').forEach(x => x.classList.remove('sel'));
    if(el) el.classList.add('sel');
    $('#btnApprove').disabled = false;
    $('#sInfo').textContent = it.kind + ' · ' + (it.bbox[2]-it.bbox[0]+1) + '×' + (it.bbox[3]-it.bbox[1]+1) +
      ' · x' + it.bbox[0] + ' z' + it.bbox[1] + ' · 旋转 ' + YAW + '°';
    load3d();
  }catch(e){
    const el2 = $('#sInfo'); if(el2) el2.textContent = '打开失败：' + e.message;
  }
}

function load3d(){
  if(!SEL3) return;
  const img = $('#p3d');
  img.onerror = () => { $('#sInfo').textContent = SEL3.kind + ' · 区域过大，无法 3D 预览（改用平面图看）'; img.removeAttribute('src'); };
  img.onload = () => { $('#sInfo').textContent = SEL3.kind + ' · ' + (SEL3.bbox[2]-SEL3.bbox[0]+1) +
    '×' + (SEL3.bbox[3]-SEL3.bbox[1]+1) + ' 高' + (SEL3.y_top - SEL3.y_min + 1) + ' · 旋转 ' + YAW + '°'; };
  const q = BOX ? ('&x0=' + BOX.x0 + '&z0=' + BOX.z0 + '&x1=' + BOX.x1 + '&z1=' + BOX.z1 +
                   '&y0=' + BOX.y0 + '&y1=' + BOX.y1) : '';
  img.src = '/api/struct3d?world=' + WORLD + '&i=' + SEL3.i + '&yaw=' + YAW + q;
}

document.querySelectorAll('.adj').forEach(b => {
  b.onclick = () => adjBox(b.dataset.a, parseInt(b.dataset.d, 10));
});

let ALLITEMS = [];

async function batchPreview(){
  const gal = $('#gal');
  gal.style.display = 'flex';
  gal.innerHTML = '<div class="note" style="grid-column:1/-1">挑选并渲染中…（每个 1-30 秒）</div>';
  if(!ALLITEMS.length){
    const d = await (await fetch('/api/mig/structs?world=' + WORLD)).json();
    ALLITEMS = (d.items || []).map((it, i) => { it.i = i; return it; });
  }
  const area = it => (it.bbox[2] - it.bbox[0] + 1) * (it.bbox[3] - it.bbox[1] + 1);
  const picks = [];
  ['房子','立体雕塑','像素画','红石结构'].forEach(kind => {
    const lim = kind === '像素画' ? 600 : 1600;
    const c = ALLITEMS.filter(it => it.kind === kind && area(it) >= 20 && area(it) <= lim &&
                                    (it.y_top - it.y_min) <= (kind === '像素画' ? 90 : 40));
    c.sort((x, y) => area(y) - area(x));
    picks.push(...c.slice(0, 2));
  });
  if(!picks.length){ gal.innerHTML = '<div class="note" style="grid-column:1/-1">没有合适的结构</div>'; return; }
  gal.innerHTML = '';
  picks.forEach(it => {
    const cell = document.createElement('a');
    const img = document.createElement('img');
    img.style.cssText = 'width:100%; height:120px; object-fit:contain; image-rendering:pixelated; display:block';
    const y0 = Math.max(-64, it.y_min - 6);
    img.src = '/api/struct3d?world=' + WORLD + '&i=' + it.i + '&yaw=0' +
              '&x0=' + it.bbox[0] + '&z0=' + it.bbox[1] + '&x1=' + it.bbox[2] + '&z1=' + it.bbox[3] +
              '&y0=' + y0 + '&y1=' + it.y_top;
    const cap = document.createElement('div');
    cap.className = 'note';
    cap.textContent = it.kind + ' · ' + (it.bbox[2]-it.bbox[0]+1) + '×' + (it.bbox[3]-it.bbox[1]+1) +
                      ' · x' + it.bbox[0] + ' z' + it.bbox[1];
    cell.appendChild(img); cell.appendChild(cap);
    cell.className = 'galcell';
    cell.dataset.i = String(it.i);
    cell.href = img.src;
    cell.target = '_blank';
    cell.style.textDecoration = 'none';
    cell.style.cssText = 'flex:0 0 168px; background:#171b1f; border:2px solid var(--line2); padding:4px; cursor:pointer';
    cell.title = '点击看大图（Ctrl+点击新开原图）';
    gal.appendChild(cell);
  });
}

if(!window.__galBound){
  window.__galBound = 1;
  document.addEventListener('click', ev => {
    const cell = ev.target.closest ? ev.target.closest('.galcell') : null;
    if(!cell) return;
    if(ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.button === 1) return;  // 交给浏览器新开
    ev.preventDefault();
    const idx = parseInt(cell.dataset.i, 10);
    const it = (ALLITEMS || []).find(x => x.i === idx);
    if(it) pick3d(it, null);
  }, true);
}

$('#btnBatch').onclick = () => { const g = $('#gal'); g.style.display = 'grid'; batchPreview(); };
$('#btnGal').onclick = () => { const g = $('#gal'); if(g.style.display === 'none'){ g.style.display = 'grid'; } else { g.style.display = 'none'; } };

$('#btnApprove').onclick = async () => {
  if(!SEL3 || !BOX) return;
  const btn = $('#btnApprove');
  btn.disabled = true; btn.textContent = '保存中…';
  try{
    const q = 'world=' + WORLD + '&kind=' + encodeURIComponent(SEL3.kind) +
      '&x0=' + BOX.x0 + '&z0=' + BOX.z0 + '&x1=' + BOX.x1 + '&z1=' + BOX.z1 +
      '&y0=' + BOX.y0 + '&y1=' + BOX.y1;
    const r = await (await fetch('/api/struct/save?' + q)).json();
    if(r.ok){
      const s = r.stats;
      $('#sInfo').textContent = '已存入备份库 ' + r.id + ' · ' + s.used + '/' + s.cells +
        ' 格 · ' + s.palette + ' 种方块 · 方块实体 ' + s.bes + ' · ' + Math.round(s.bytes/1024) + ' KB';
    } else {
      $('#sInfo').textContent = '保存失败：' + (r.error || '未知');
    }
  }catch(e){ $('#sInfo').textContent = '保存失败：' + e.message; }
  btn.disabled = false; btn.textContent = '通过并存入备份库';
};

$('#yawL').onclick = () => { YAW = (YAW + 270) % 360; load3d(); };
$('#yawR').onclick = () => { YAW = (YAW + 90) % 360; load3d(); };

/* ---------- 交互 ---------- */
cvs.addEventListener('mousedown', ev => {
  if(!VIEW) return;
  ev.preventDefault();
  const [mx, my] = mouseCanvas(ev);
  const [wx, wz] = c2w(mx, my);
  if(SEL){
    const b = SEL.bbox;
    if(wx >= b[0] && wx <= b[2] + 1 && wz >= b[1] && wz <= b[3] + 1){
      DRAG = {mode: 'move', sx: wx, sz: wz, base: b.slice()};
      return;
    }
  }
  DRAG = {mode: 'pan', sx: mx, sy: my, cx: VIEW.cx, cz: VIEW.cz};
});

cvs.addEventListener('mousemove', ev => {
  if(!VIEW || !DRAG) return;
  const [mx, my] = mouseCanvas(ev);
  if(DRAG.mode === 'move'){
    const [wx, wz] = c2w(mx, my);
    const dx = Math.round(wx - DRAG.sx), dz = Math.round(wz - DRAG.sz);
    const b = DRAG.base;
    DST = [b[0] + dx, b[1] + dz, b[2] + dx, b[3] + dz];
    $('#dstBox').textContent = DST.join(', ');
    $('#delta').textContent = 'dx=' + dx + ', dz=' + dz;
    drawBoxes();
  }else{
    VIEW.cx = DRAG.cx - (mx - DRAG.sx) / VIEW.z;
    VIEW.cz = DRAG.cz - (my - DRAG.sy) / VIEW.z;
    draw();
  }
});

window.addEventListener('mouseup', () => {
  if(DRAG && DRAG.mode === 'pan') ensure();
  DRAG = null;
});

cvs.addEventListener('wheel', ev => {
  if(!VIEW) return;
  ev.preventDefault();
  const [mx, my] = mouseCanvas(ev);
  const [wx, wz] = c2w(mx, my);
  VIEW.z = Math.max(0.25, Math.min(8, VIEW.z * (ev.deltaY > 0 ? 1 / 1.25 : 1.25)));
  const [nx, ny] = c2w(mx, my);
  VIEW.cx += wx - nx;
  VIEW.cz += wz - ny;
  draw();
}, {passive: false});

$('#zoomInp').onchange = () => {
  if(!VIEW) return;
  const v = parseFloat($('#zoomInp').value);
  if(isFinite(v)) { VIEW.z = Math.max(0.1, Math.min(16, v)); draw(); }
};

$('#btnScan').onclick = () => loadMarks();
$('#btnReset').onclick = () => { TILES = []; VIEW = null; loadOverview(); loadMarks(); };
$('#chkStruct').onchange = () => drawBoxes();
$('#yMax').onchange = () => { TILES = []; VIEW = null; loadOverview(); };
$('#padInp').onchange = () => { TILES = []; VIEW = null; loadOverview(); };
$('#yView').onchange = () => { TILES = []; VIEW = null; loadOverview(); };

/* ---------- 切换 ---------- */
function load3D(){
  const f = document.getElementById('m3frame');
  if(!f) return;
  const x = (document.getElementById('m3x').value || '-11').trim();
  const z = (document.getElementById('m3z').value || '1').trim();
  const y = (document.getElementById('m3y').value || '-64').trim();
  f.src = 'map3d.html?world=' + encodeURIComponent(WORLD) + '&x=' + encodeURIComponent(x) + '&z=' + encodeURIComponent(z)
        + '&y=' + encodeURIComponent(y) + '&dist=120&pitch=0.6';
  const inf = document.getElementById('m3info');
  if(inf) inf.textContent = '中心 ' + x + ' ' + y + ' ' + z;
}
function switchPanel(id){
  const h = id === 'panelMig' ? '#mig' : (id === 'panelStruct' ? '#struct' : (id === 'panelLag' ? '#lag' : (id === 'panelRing' ? '#ring' : (id === 'panel3D' ? '#3d' : '#deny'))));
  if(location.hash !== h) history.replaceState(null, '', h);
  document.querySelectorAll('.feat').forEach(el => el.classList.toggle('sel', el.dataset.panel === id));
  ['panelDeny', 'panelMig', 'panelStruct', 'panelLag', 'panelRing', 'panel3D'].forEach(pid => {
    const el = document.getElementById(pid);
    if(el) el.style.display = (pid === id) ? '' : 'none';
  });
  if(id === 'panelMig' && !VIEW) loadOverview();
  if(id === 'panelLag' && !window.__lagLoaded) loadLag();
  if(id === 'panelRing' && !window.__ringLoaded) { window.__ringLoaded = 1; ringSources(); }
  if(id === 'panel3D'){ const f = document.getElementById('m3frame'); if(f && !f.src) load3D(); }
  if(id === 'panelStruct'){
    if(!SEL3) loadStructList();
    if($('#gal') && $('#gal').style.display === 'none') batchPreview();
  }
  if(id === 'panelMig' && !MARKS) loadMarks();
}
document.querySelectorAll('.feat').forEach(el => {
  el.onclick = () => switchPanel(el.dataset.panel || '');
});

/* ---------- 启动 ---------- */
(async () => {
  try{
    await loadWorlds();
    await poll();
    (() => { const b = document.getElementById('m3go'); if(b) b.onclick = load3D; })();
    switchPanel(location.hash === '#mig' ? 'panelMig' : (location.hash === '#struct' ? 'panelStruct' : (location.hash === '#lag' ? 'panelLag' : (location.hash === '#ring' ? 'panelRing' : (location.hash === '#3d' ? 'panel3D' : 'panelDeny')))));
    if(location.hash === '#mig'){ loadOverview(); loadMarks(); }
    setInterval(poll, 1500);
    setInterval(() => { const c = $('#clock'); if(c) c.textContent = new Date().toLocaleString('zh-CN'); }, 1000);
  }catch(e){ const el = $('#step'); if(el) el.textContent = '启动失败：' + e.message; }
})();

/* ---------- 功能 1：填 deny 一条龙 ---------- */
async function runDeny(dry){
  const btnR = $('#btnRun'), btnD = $('#btnDry');
  btnR.disabled = true; btnD.disabled = true;
  $('#step').textContent = dry ? '试运行启动…' : '执行启动…';
  $('#pBar').style.width = '0%';
  $('#log').textContent = '';
  try{
    const body = JSON.stringify({
      world: WORLD,
      y_wall: parseInt($('#yWall').value, 10),
      y_edge: parseInt($('#yEdge').value, 10),
      y_fill: parseInt($('#yFill').value, 10),
      dry: !!dry,
    });
    const r = await fetch('/api/run', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: body});
    const j = await r.json();
    if(!j.started){
      $('#step').textContent = '启动失败：' + (j.error || JSON.stringify(j));
      btnR.disabled = false; btnD.disabled = false;
    }
  }catch(e){
    $('#step').textContent = '启动失败：' + e.message;
    btnR.disabled = false; btnD.disabled = false;
  }
}

if($('#btnRun')) $('#btnRun').onclick = () => runDeny(false);
if($('#btnDry')) $('#btnDry').onclick = () => runDeny(true);


/* ---------- 功能 4：卡顿寻找（重新补回） ---------- */
let LAG = null;

async function loadLag(force){
  const info = $('#lagInfo');
  if(info) info.textContent = '扫描中…（首次约 40 秒，之后有缓存）';
  try{
    const r = await (await fetch('/api/lag/scan?world=' + WORLD + (force ? '&refresh=1' : ''))).json();
    if(r.error){ if(info) info.textContent = '失败：' + r.error; return; }
    LAG = r; window.__lagLoaded = 1;
    renderLag();
  }catch(e){ if(info) info.textContent = '失败：' + e.message; }
}

let LAGIGN = new Set();
let DIMF = new Set();          // 维度筛选，空 = 全部

function dimName(d){
  d = (d === undefined || d === null) ? 0 : d;
  if(d === 0) return '主世界';
  if(d === 1) return '下界';
  if(d === 2) return '末地';
  return 'dm' + d;
}

function closeDimMenu(){
  const m = document.getElementById('dimMenu');
  if(m) m.remove();
}

function openDimMenu(ev){
  closeDimMenu();
  if(!LAG) return;
  const cnt = {};
  LAG.rows.forEach(r => { const d = (r.dim === undefined ? 0 : r.dim); cnt[d] = (cnt[d] || 0) + 1; });
  const dims = Object.keys(cnt).map(Number).sort((x, y) => x - y);
  const box = document.createElement('div');
  box.id = 'dimMenu';
  const rect = ev.target.getBoundingClientRect();
  box.style.cssText = 'position:fixed; left:' + rect.left + 'px; top:' + (rect.bottom + 2) +
    'px; z-index:99; background:var(--panel2); border:2px solid var(--line); padding:6px; min-width:150px; box-shadow:4px 4px 0 rgba(0,0,0,.4)';
  dims.forEach(d => {
    const lab = document.createElement('label');
    lab.style.cssText = 'display:flex; gap:6px; align-items:center; padding:2px 4px; font-size:12px; cursor:pointer';
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.checked = (DIMF.size === 0) || DIMF.has(d);
    cb.onchange = () => {
      // 第一次改动时把"全选"固化成显式集合
      if(DIMF.size === 0){ dims.forEach(x => DIMF.add(x)); }
      if(cb.checked) DIMF.add(d); else DIMF.delete(d);
      if(DIMF.size === dims.length) DIMF.clear();     // 全选 = 不过滤
      renderLag();
    };
    lab.appendChild(cb);
    lab.appendChild(document.createTextNode(dimName(d) + '  (' + cnt[d] + ')'));
    box.appendChild(lab);
  });
  const all = document.createElement('button');
  all.type = 'button';
  all.textContent = '全部显示';
  all.style.cssText = 'width:100%; margin-top:4px; font-size:11px';
  all.onclick = () => { DIMF.clear(); closeDimMenu(); renderLag(); };
  box.appendChild(all);
  document.body.appendChild(box);
}

document.addEventListener('click', ev => {
  const th = document.getElementById('thDim');
  const menu = document.getElementById('dimMenu');
  if(th && th.contains(ev.target)){ openDimMenu(ev); return; }
  if(menu && !menu.contains(ev.target)) closeDimMenu();
}, true);

function dimLabel(d){
  d = (d === undefined || d === null) ? 0 : d;
  if(d === 0) return '主世界';
  if(d === 1) return '下界';
  if(d === 2) return '末地';
  return 'dm' + d;
}

function lagKey(r){ return (r.dim === undefined ? 0 : r.dim) + ':' + r.pos.join(':'); }

async function toggleIgnore(r){
  const key = lagKey(r);
  const on = LAGIGN.has(key) ? 0 : 1;
  try{
    const j = await (await fetch('/api/lag/ignore?world=' + WORLD + '&key=' + encodeURIComponent(key) + '&on=' + on)).json();
    if(j.ok){ LAG.ignored = j.ignored; LAGIGN = new Set(j.ignored); renderLag(); }
  }catch(e){}
}

function renderLag(){
  if(!LAG) return;
  LAGIGN = new Set(LAG.ignored || []);
  const onlyFull = $('#lagFull').checked, onlyData = $('#lagData').checked;
  const onlyUnignored = $('#lagUnignored') && $('#lagUnignored').checked;
  const onlyNested = $('#lagNested') && $('#lagNested').checked;
  let rows = LAG.rows;
  if(onlyFull) rows = rows.filter(r => r.full);
  if(onlyData) rows = rows.filter(r => r.data > 0);
  if(onlyUnignored) rows = rows.filter(r => !LAGIGN.has(lagKey(r)));
  if(onlyNested) rows = rows.filter(r => (r.nested || 0) > 0);
  if(DIMF.size) rows = rows.filter(r => DIMF.has(r.dim === undefined ? 0 : r.dim));
  const body = $('#lagBody');
  body.innerHTML = '';
  rows.slice(0, 800).forEach(r => {
    const key = lagKey(r);
    const off = LAGIGN.has(key);
    const tr = document.createElement('tr');
    tr.style.borderTop = '1px solid var(--line2)';
    if(off) tr.style.opacity = '0.45';
    const td = (txt, align, color) => {
      const t = document.createElement('td');
      t.textContent = txt; t.style.padding = '4px 6px';
      if(align) t.style.textAlign = align;
      if(color) t.style.color = color;
      if(off) t.style.textDecoration = 'line-through';
      return t;
    };
    tr.appendChild(td(dimName(r.dim)));
    tr.appendChild(td(r.type));
    tr.appendChild(td(r.pos.join(' ')));
    tr.appendChild(td(r.used + '/' + r.cap, 'right'));
    tr.appendChild(td(r.full ? '满' : '', 'center', r.full ? '#c05a4a' : ''));
    tr.appendChild(td(r.data ? String(r.data) : '', 'center', r.data ? '#d9c04a' : ''));
    tr.appendChild(td(r.nested ? String(r.nested) : '', 'center', r.nested ? '#c05a4a' : ''));
    const ts = td((r.samples || []).join(' · '));
    ts.style.maxWidth = '240px'; ts.style.overflow = 'hidden';
    ts.style.textOverflow = 'ellipsis'; ts.style.whiteSpace = 'nowrap';
    tr.appendChild(ts);
    const tdb = document.createElement('td');
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.textContent = off ? '恢复' : '忽略';
    btn.style.cssText = 'padding:1px 6px; font-size:11px';
    btn.onclick = () => toggleIgnore(r);
    tdb.appendChild(btn);
    tr.appendChild(tdb);
    body.appendChild(tr);
  });
  const kinds = Object.entries(LAG.kinds || {}).map(([k, v]) => k + ':' + v).join('  ');
  const ign = LAGIGN.size;
  const fdim = DIMF.size ? ' · 仅 ' + Array.from(DIMF).sort((x,y)=>x-y).map(dimName).join('/') : '';
  $('#lagInfo').textContent = '容器 ' + LAG.total + ' · 装满 ' + LAG.full + ' · +data ' + LAG.withdata +
    ' · 嵌套 ' + (LAG.nested || 0) + ' · 已忽略 ' + ign +
    ' · 显示 ' + Math.min(rows.length, 800) + (rows.length > 800 ? '/' + rows.length : '') + fdim + '   ' + kinds;
}

if($('#btnLagScan')) $('#btnLagScan').onclick = () => loadLag(true);
if($('#lagFull')) $('#lagFull').onchange = () => renderLag();
if($('#lagData')) $('#lagData').onchange = () => renderLag();
if($('#lagUnignored')) $('#lagUnignored').onchange = () => renderLag();
if($('#lagNested')) $('#lagNested').onchange = () => renderLag();


/* ---------- 功能 5：白圈还原 ---------- */
async function ringSources(){
  try{
    const r = await fetch('/api/ring/sources');
    const j = await r.json();
    const sel = $('#ringSrc');
    if(!sel) return;
    sel.innerHTML = (j.sources || []).map(s => '<option value="' + s.path + '">' + s.name + '</option>').join('');
  }catch(e){}
}

async function ringPreview(){
  const x = $('#ringX').value.trim(), z = $('#ringZ').value.trim();
  const info = $('#ringInfo');
  info.textContent = '定位中…';
  try{
    const r = await fetch('/api/ring/preview?world=' + WORLD + '&x=' + x + '&z=' + z);
    const j = await r.json();
    if(!j.ok){ info.textContent = '失败：' + (j.error || ''); return; }
    info.textContent = '白圈 x[' + j.bbox[0] + '..' + j.bbox[2] + '] z[' + j.bbox[1] + '..' + j.bbox[3] + '] · 内部 ' + j.cells + ' 格';
    $('#ringBox').innerHTML =
      '<table class="lagt"><tr><th>当前库</th><th>数值</th></tr>' +
      '<tr><td>方块</td><td>' + j.cur.blocks + '</td></tr>' +
      '<tr><td>y 范围</td><td>' + j.cur.ymin + ' .. ' + j.cur.ymax + '</td></tr>' +
      '<tr><td>方块实体</td><td>' + j.cur.bes + '</td></tr></table>';
  }catch(e){ info.textContent = '失败：' + e.message; }
}

async function ringRun(){
  const x = $('#ringX').value.trim(), z = $('#ringZ').value.trim();
  const src = $('#ringSrc').value;
  if(!src){ $('#ringInfo').textContent = '先选备份'; return; }
  if(!confirm('将用该备份覆盖这个白圈内部，继续？')) return;
  const r = await fetch('/api/ring/run?world=' + WORLD + '&x=' + x + '&z=' + z + '&src=' + encodeURIComponent(src));
  const j = await r.json();
  $('#ringInfo').textContent = j.ok ? '已启动，进度见上方任务栏' : ('失败：' + (j.error || ''));
}

if($('#btnRingPrev')) $('#btnRingPrev').onclick = ringPreview;
if($('#btnRingRun')) $('#btnRingRun').onclick = ringRun;

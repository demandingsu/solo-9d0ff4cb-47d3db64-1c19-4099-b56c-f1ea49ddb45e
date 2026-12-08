/* 展板双面挂条限深工作台 —— 原生 JS，无构建步骤 */
'use strict';

const DEMO_PAYLOAD = {
  name: '演示展板 · 双面四挂条（28mm 板）',
  width_mm: 1200, height_mm: 800, thickness_mm: 28,
  strips: [
    { face: 'front', label: '挂条1 · 正面上沿', holes: [
      { x_mm: 200, y_mm: 200, diameter_mm: 8 },
      { x_mm: 900, y_mm: 200, diameter_mm: 8 } ] },
    { face: 'back', label: '挂条2 · 背面上沿', holes: [
      { x_mm: 1000, y_mm: 200, diameter_mm: 8 },
      { x_mm: 300, y_mm: 200, diameter_mm: 8 } ] },
    { face: 'front', label: '挂条3 · 正面下沿', holes: [
      { x_mm: 300, y_mm: 600, diameter_mm: 6 },
      { x_mm: 700, y_mm: 600, diameter_mm: 6 } ] },
    { face: 'back', label: '挂条4 · 背面下沿', holes: [
      { x_mm: 897, y_mm: 601, diameter_mm: 6 },
      { x_mm: 200, y_mm: 600, diameter_mm: 6 } ] },
  ],
};

const FACE_CN = { front: '正面', back: '背面' };
const STATUS_CN = { active: '当前生效', retired: '已停用', infeasible: '排不出方案' };
const SOURCE_CN = {
  create: '首次生成', demo: '演示案例', actual_replan: '实测后重排',
  generate: '重新排方案', regenerate: '变更后重排',
};
const RETIRE_REASON_CN = {
  actual_updated: '实钻深度已更新，旧表自动停用',
  manual_regenerate: '手动重新排方案',
  board_updated: '展板参数已修改',
  strips_changed: '挂条 / 孔位已变更',
  rule_violation: '旧表含不合规档位（0.5 mm 刻度 / B 档规则），已停用待重排',
};

const state = { detail: null, plan: null, viewChoice: {}, viewReport: null, preview: false };

const $ = (id) => document.getElementById(id);

function esc(v) {
  return String(v === null || v === undefined ? '' : v).replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}
function fmt(n, digits = 1) {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return '—';
  return String(Number(Number(n).toFixed(digits)));
}
function faceCn(f) { return FACE_CN[f] || f; }

async function api(path, options = {}) {
  const opts = { method: options.method || 'GET', headers: {} };
  if (options.body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(options.body);
  }
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch (_) { /* 非 JSON */ }
  if (!res.ok) {
    const err = new Error((data && data.error) || `请求失败（HTTP ${res.status}）`);
    err.status = res.status; err.data = data;
    throw err;
  }
  return data;
}

let toastTimer = null;
function toast(msg, kind = '') {
  const el = $('toast');
  el.textContent = msg;
  el.className = 'toast' + (kind ? ` toast-${kind}` : '');
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.hidden = true; }, 3600);
}

/* ================================================================ 录入表单 */
let cardUid = 0;

function holeRowHtml(seq, h) {
  h = h || {};
  return `
    <div class="hole-row">
      <span class="hole-tag">孔${seq + 1}</span>
      <label class="field"><span>孔心 X · 距该面所见左缘 (mm)</span>
        <input type="number" class="h-x" min="0" step="1" inputmode="decimal"
               value="${h.x_mm !== undefined ? esc(h.x_mm) : ''}" placeholder="如 200"></label>
      <label class="field"><span>孔心 Y · 距该面所见上缘 (mm)</span>
        <input type="number" class="h-y" min="0" step="1" inputmode="decimal"
               value="${h.y_mm !== undefined ? esc(h.y_mm) : ''}" placeholder="如 200"></label>
      <label class="field field-dia"><span>孔径 Ø (mm)</span>
        <input type="number" class="h-d" min="0.1" step="0.5" inputmode="decimal"
               value="${h.diameter_mm !== undefined ? esc(h.diameter_mm) : ''}" placeholder="如 6"></label>
    </div>`;
}

function stripCardHtml(strip) {
  strip = strip || {};
  const face = strip.face || 'front';
  const uid = `sc${++cardUid}`;
  return `
  <div class="strip-card ${face}" data-uid="${uid}" data-face="${face}">
    <div class="strip-head">
      <span class="strip-index">挂条 <b class="seq-num"></b></span>
      <div class="seg" role="group" aria-label="面别">
        <button type="button" data-face="front" class="${face === 'front' ? 'active-front' : ''}">正面</button>
        <button type="button" data-face="back" class="${face === 'back' ? 'active-back' : ''}">背面</button>
      </div>
      <input class="strip-name" type="text" maxlength="40" placeholder="挂条名称（可选）"
             value="${esc(strip.label || '')}">
      <button type="button" class="btn btn-danger-ghost btn-mini btn-remove-strip">删除此挂条</button>
    </div>
    ${holeRowHtml(0, strip.holes ? strip.holes[0] : null)}
    ${holeRowHtml(1, strip.holes ? strip.holes[1] : null)}
  </div>`;
}

function renumberStrips() {
  const cards = [...$('stripEditor').querySelectorAll('.strip-card')];
  cards.forEach((c, i) => { c.querySelector('.seq-num').textContent = i + 1; });
  const n = cards.length;
  const pill = $('stripCount');
  pill.textContent = `${n} / ${16}`;
  pill.classList.toggle('full', n >= 16);
  $('btnAddStrip').disabled = n >= 16;
}

function addStrip(strip) {
  if ($('stripEditor').querySelectorAll('.strip-card').length >= 16) {
    toast('最多 16 根挂条', 'error');
    return;
  }
  $('stripEditor').insertAdjacentHTML('beforeend', stripCardHtml(strip));
  renumberStrips();
}

function fillForm(payload) {
  $('fName').value = payload.name || '未命名展板';
  $('fWidth').value = payload.width_mm;
  $('fHeight').value = payload.height_mm;
  $('fThickness').value = payload.thickness_mm;
  $('stripEditor').innerHTML = '';
  (payload.strips || []).forEach((s) => addStrip(s));
  if (!payload.strips || payload.strips.length === 0) { addStrip(); addStrip(); }
  renumberStrips();
  $('formErrors').hidden = true;
}

function resetForm() {
  fillForm({
    name: '未命名展板', width_mm: 1200, height_mm: 800, thickness_mm: 28,
    strips: [{ face: 'front' }, { face: 'front' }],
  });
  document.querySelectorAll('#boardForm input.invalid').forEach((i) => i.classList.remove('invalid'));
}

function setFormErrors(errors) {
  const box = $('formErrors');
  if (!errors || errors.length === 0) { box.hidden = true; box.innerHTML = ''; return; }
  box.hidden = false;
  box.innerHTML = `<b>请修正以下问题后再提交：</b><ul>${errors.map((e) => `<li>${esc(e)}</li>`).join('')}</ul>`;
}

function collectForm() {
  document.querySelectorAll('#boardForm input.invalid').forEach((i) => i.classList.remove('invalid'));
  const errors = [];
  const num = (el, label, { positive = true } = {}) => {
    const raw = el.value.trim();
    const v = Number(raw);
    if (raw === '' || !Number.isFinite(v)) { errors.push(`${label}必须填写数字`); el.classList.add('invalid'); return null; }
    if (positive && v <= 0) { errors.push(`${label}必须大于 0`); el.classList.add('invalid'); return null; }
    return v;
  };
  const name = $('fName').value.trim() || '未命名展板';
  const width = num($('fWidth'), '板宽');
  const height = num($('fHeight'), '板高');
  const thickness = num($('fThickness'), '板厚');

  const strips = [];
  const cards = [...$('stripEditor').querySelectorAll('.strip-card')];
  if (cards.length === 0) errors.push('至少添加 1 根挂条（每根含 2 个孔）');
  cards.forEach((card, si) => {
    const face = card.dataset.face;
    const label = card.querySelector('.strip-name').value.trim();
    const rows = [...card.querySelectorAll('.hole-row')];
    const holes = rows.map((row, hi) => {
      const xEl = row.querySelector('.h-x'), yEl = row.querySelector('.h-y'), dEl = row.querySelector('.h-d');
      const x = num(xEl, `挂条${si + 1} 孔${hi + 1} X`);
      const y = num(yEl, `挂条${si + 1} 孔${hi + 1} Y`);
      const d = num(dEl, `挂条${si + 1} 孔${hi + 1} 孔径`);
      return { x_mm: x, y_mm: y, diameter_mm: d };
    });
    strips.push({ face, label, holes });
  });
  if (errors.length) { setFormErrors(errors); return null; }
  setFormErrors([]);
  return { name, width_mm: width, height_mm: height, thickness_mm: thickness, strips };
}

/* ================================================================ 展板列表 */
async function loadBoards(selectId) {
  const listEl = $('boardList');
  try {
    const data = await api('/api/boards');
    state.boards = data.boards || [];
    if (state.boards.length === 0) {
      listEl.innerHTML = '<p class="muted">还没有保存的展板。录入后点「保存并生成限深方案」，或使用右上角演示按钮。</p>';
      return;
    }
    listEl.innerHTML = state.boards.map((b) => {
      let badge = '';
      if (b.latest_plan_status === 'active') {
        badge = `<span class="badge badge-active">最薄 ${fmt(b.latest_min_residual)} mm</span>`;
      } else if (b.latest_plan_status === 'infeasible') {
        badge = '<span class="badge badge-infeasible">排不出方案</span>';
      } else if (b.latest_plan_status === 'retired') {
        badge = '<span class="badge badge-retired">旧表已停用</span>';
      }
      return `
      <button type="button" class="board-item ${state.detail && state.detail.id === b.id ? 'active' : ''}" data-board="${b.id}">
        <span>
          <span class="b-name">${esc(b.name)}</span><br>
          <span class="b-meta">${fmt(b.width_mm, 0)}×${fmt(b.height_mm, 0)}×${fmt(b.thickness_mm)} mm ·
            ${b.strip_count} 挂条 · ${b.hole_count} 孔</span>
        </span>
        <span class="b-badges">${badge}</span>
      </button>`;
    }).join('');
    if (selectId) await openBoard(selectId);
  } catch (err) {
    listEl.innerHTML = `<p class="muted">展板列表加载失败：${esc(err.message)}</p>`;
  }
}

/* ================================================================ 工作台渲染 */
async function openBoard(id) {
  try {
    const data = await api(`/api/boards/${id}`);
    renderDetail(data.board);
    document.querySelectorAll('.board-item').forEach((el) =>
      el.classList.toggle('active', Number(el.dataset.board) === id));
  } catch (err) {
    toast(err.message, 'error');
  }
}

function renderDetail(b) {
  state.detail = b;
  state.plan = b.plan || null;
  state.viewChoice = state.plan ? { ...state.plan.choice } : {};
  state.viewReport = state.plan ? state.plan.report : null;
  state.preview = false;

  $('emptyState').hidden = true;
  $('workspace').hidden = false;
  $('wsTitle').textContent = b.name;
  const holeCount = b.strips.reduce((n, s) => n + s.holes.length, 0);
  $('wsMeta').textContent =
    `宽 ${fmt(b.width_mm, 0)} × 高 ${fmt(b.height_mm, 0)} × 厚 ${fmt(b.thickness_mm)} mm · ` +
    `${b.strips.length} 根挂条 · ${holeCount} 个孔 · 最近更新 ${b.updated_at || b.created_at}`;

  renderAlert();
  renderDiagram(b);
  renderPlan();
  renderHistory(b.plans || []);
  renderAudits(b.depth_audits || []);
}

function renderAlert() {
  const box = $('planAlert');
  const p = state.plan;
  const b = state.detail || {};
  box.hidden = true;
  box.className = 'alert';
  if (!p) {
    box.classList.add('alert-warn');
    box.innerHTML = '该展板还没有方案，请点击「重新排方案」。';
    box.hidden = false;
    return;
  }
  if (p.status === 'infeasible') {
    box.classList.add('alert-error');
    const diags = (p.diagnostics || []).map((d) => `<li>${esc(d)}</li>`).join('');
    box.innerHTML = `<b>⚠ 排不出满足「余厚严格为正」的方案，实测数据已照常保存。</b>
      <div>${esc(p.message)}</div>${diags ? `<ul>${diags}</ul>` : ''}`;
    box.hidden = false;
  } else if (p.status === 'retired') {
    box.classList.add('alert-warn');
    const violations = (b.rule_check && b.rule_check.violations) || [];
    if (b.rule_check && b.rule_check.needs_replan) {
      const rules = b.rule_check.rules || [];
      box.innerHTML = `<b>在用方案表含不合规档位，已按新规则停用。</b>
        <div>请点击「↻ 重新排方案」按 0.5 mm 刻度与 B 档规则重排；历史表与原实测仍可在下方查看。</div>
        ${violations.length ? `<ul>${violations.map((v) => `<li>${esc(v)}</li>`).join('')}</ul>` : ''}
        ${rules.length ? `<div class="hint">现行规则：${rules.map((r) => esc(r)).join('；')}</div>` : ''}`;
    } else {
      box.innerHTML = `<b>当前方案表已停用</b>（${esc(RETIRE_REASON_CN[p.retired_reason] || p.retired_reason || '已有新版本')}）。请查看下方最新版本。`;
    }
    box.hidden = false;
  } else {
    box.classList.add('alert-ok');
    box.innerHTML = `✅ ${esc(p.message)}`;
    box.hidden = false;
  }
}

/* ------------------------------------------------------------ SVG 投影图 */
function flatHoles(b) {
  const out = [];
  b.strips.forEach((s, si) => {
    s.holes.forEach((h, hi) => {
      out.push({
        ...h,
        face: s.face,
        stripLabel: s.label || `挂条${s.seq || si + 1}`,
        seq: h.seq || hi + 1,
        key: `h${h.id}`,
        short: `${s.seq || si + 1}${s.face === 'front' ? '正' : '背'}${h.seq || hi + 1}`,
      });
    });
  });
  return out;
}

function renderDiagram(b) {
  const W = b.width_mm, H = b.height_mm;
  const VW = 780, VH = 500, PAD = 34;
  const scale = Math.min((VW - 2 * PAD) / W, (VH - 2 * PAD - 26) / H);
  const ox = (VW - W * scale) / 2;
  const oy = 30 + (VH - 30 - PAD - H * scale) / 2;
  const X = (x) => ox + x * scale;
  const Y = (y) => oy + y * scale;
  const holes = flatHoles(b);
  const proj = new Map();
  holes.forEach((h) => {
    const px = h.face === 'back' ? W - h.x_mm : h.x_mm;
    proj.set(h.key, { x: px, y: h.y_mm });
  });

  // 正反重叠对
  const overlaps = [];
  for (let i = 0; i < holes.length; i++) {
    for (let j = i + 1; j < holes.length; j++) {
      const a = holes[i], c = holes[j];
      if (a.face === c.face) continue;
      const pa = proj.get(a.key), pc = proj.get(c.key);
      const dist = Math.hypot(pa.x - pc.x, pa.y - pc.y);
      const rs = (a.diameter_mm + c.diameter_mm) / 2;
      if (dist <= rs + 1e-6) overlaps.push({ a, c, pa, pc });
    }
  }

  let svg = `<svg viewBox="0 0 ${VW} ${VH}" xmlns="http://www.w3.org/2000/svg" role="img"
    aria-label="展板正反面孔位投影图">`;
  svg += `<text x="${ox}" y="${oy - 10}" font-size="12" fill="#64748b">所见左上角 (0,0)</text>`;
  svg += `<rect x="${ox}" y="${oy}" width="${W * scale}" height="${H * scale}" rx="4"
    fill="#ffffff" stroke="#334155" stroke-width="2"/>`;
  svg += `<text x="${ox + W * scale / 2}" y="${oy - 10}" font-size="13" font-weight="700" fill="#334155" text-anchor="middle">宽 ${fmt(W, 0)} mm</text>`;
  svg += `<text x="${ox + W * scale + 8}" y="${oy + H * scale / 2}" font-size="13" font-weight="700" fill="#334155"
    transform="rotate(90 ${ox + W * scale + 8} ${oy + H * scale / 2})" text-anchor="middle">高 ${fmt(H, 0)} mm</text>`;

  overlaps.forEach((o) => {
    svg += `<line x1="${X(o.pa.x)}" y1="${Y(o.pa.y)}" x2="${X(o.pc.x)}" y2="${Y(o.pc.y)}"
      stroke="#dc2626" stroke-width="1.6" stroke-dasharray="5 3" opacity="0.85"/>`;
    svg += `<circle cx="${X((o.pa.x + o.pc.x) / 2)}" cy="${Y((o.pa.y + o.pc.y) / 2)}" r="3.5" fill="#dc2626"/>`;
  });

  holes.forEach((h) => {
    const p = proj.get(h.key);
    const cx = X(p.x), cy = Y(p.y);
    const rVis = Math.max(3.2, (h.diameter_mm / 2) * scale);
    const isFront = h.face === 'front';
    svg += `<circle cx="${cx}" cy="${cy}" r="${rVis}"
      fill="${isFront ? 'rgba(29,78,216,.28)' : 'rgba(194,65,12,.22)'}"
      stroke="${isFront ? '#1d4ed8' : '#c2410c'}" stroke-width="2"
      ${isFront ? '' : 'stroke-dasharray="5 3"'}>`;
    svg += `<title>${esc(h.stripLabel)} · ${faceCn(h.face)}孔${h.seq}｜X=${fmt(h.x_mm, 0)} Y=${fmt(h.y_mm, 0)} Ø${fmt(h.diameter_mm)}</title></circle>`;
    svg += `<text x="${cx}" y="${cy - rVis - 4}" font-size="10.5" font-weight="700"
      fill="${isFront ? '#1e40af' : '#9a3412'}" text-anchor="middle">${esc(h.short)}</text>`;
  });
  svg += `</svg>`;
  $('diagram').innerHTML = svg;
}

/* ------------------------------------------------------------ 方案与表格 */
function comboDepthText(sc, combo) {
  return sc.holes.map((h) => `孔${h.seq} ${fmt(combo.depths[h.key])}`).join(' / ') + ' mm';
}

function renderPlan() {
  const b = state.detail;
  const p = state.plan;
  const meta = $('optimizeMeta');
  const summary = $('planSummary');
  const choicesEl = $('stripChoices');
  const tbody = $('holeTableBody');
  const critEl = $('criticalList');
  const hint = $('previewHint');

  if (!p || !p.combos || p.combos.length === 0) {
    meta.textContent = '';
    summary.innerHTML = '<p class="muted">暂无方案。</p>';
    choicesEl.innerHTML = '';
    tbody.innerHTML = '';
    critEl.innerHTML = '';
    hint.textContent = '';
    return;
  }

  const bestChoice = p.choice || {};
  const report = state.viewReport || p.report;
  const choice = state.viewChoice;
  const isPreview = state.preview;

  meta.textContent = p.meta && p.meta.total_assignments
    ? `共枚举 ${p.meta.total_assignments} 种选组（2^${p.combos.length}）` : '';

  if (report) {
    const good = report.feasible;
    summary.innerHTML = `
      <div class="plan-line">
        <span class="big-num ${good ? '' : 'bad'}">${fmt(report.min_residual_mm, 2)}<small style="font-size:13px"> mm</small></span>
        <div>
          <b>${isPreview ? '手动预览选组' : '系统最优选组'}的全局最薄余厚${good ? '（严格为正 ✓）' : '（非正 ✗）'}</b><br>
          <span class="muted">${esc(p.message)}</span>
        </div>
      </div>`;
  } else {
    summary.innerHTML = `<div class="plan-line"><span class="big-num bad">—</span>
      <div><b>当前版本无可行选组</b><br><span class="muted">${esc(p.message)}</span></div></div>`;
  }

  choicesEl.innerHTML = p.combos.map((sc) => {
    const bestIdx = Number(bestChoice[String(sc.strip_id)] ?? 0);
    const curIdx = Number(choice[String(sc.strip_id)] ?? bestIdx ?? 0);
    const cardCls = [];
    if (!isPreview && curIdx === bestIdx && p.status === 'active') cardCls.push('selected-best');
    if (isPreview) cardCls.push('preview');
    return `
    <div class="choice-card ${cardCls.join(' ')}" data-strip-card="${sc.strip_id}">
      <h4>${esc(sc.label)}
        <span class="face-tag ${sc.face}">${faceCn(sc.face)}</span>
        ${!isPreview && curIdx === bestIdx && p.status === 'active' ? '<span class="co-tag best">系统最优</span>' : ''}
        ${isPreview ? '<span class="co-tag preview">手动预览</span>' : ''}
      </h4>
      <div class="choice-options">
        ${sc.combos.map((c) => {
          const checked = curIdx === c.index ? 'checked' : '';
          const isBestOpt = bestIdx === c.index;
          const unavailable = c.available === false;
          return `
          <label class="choice-opt ${unavailable ? 'unavailable' : ''}">
            <input type="radio" name="choice-${sc.strip_id}" data-strip="${sc.strip_id}"
                   data-idx="${c.index}" ${checked} ${(p.status !== 'active' || unavailable) ? 'disabled' : ''}>
            <span>
              <span class="co-name">${c.code}｜${esc(c.name.split('·')[1] || c.name.trim())}</span>
              <span class="co-depths">${esc(comboDepthText(sc, c))}</span>
              ${unavailable ? `<span class="co-blocked">B 档不可用：无合规刻度（须达到下限、不超过加深目标且留 ≥1 mm 板厚）</span>` : ''}
            </span>
            <span class="co-tag ${unavailable ? 'blocked' : isBestOpt ? 'best' : ''}">${c.code}${unavailable ? ' 不可用' : ''}</span>
          </label>`;
        }).join('')}
      </div>
    </div>`;
  }).join('');

  // 孔表（以数据库孔为准，合并两搭配深度、当前采用深度与实测值）
  tbody.innerHTML = b.strips.map((s, si) => s.holes.map((h, hi) => {
    const sc = p.combos.find((c) => String(c.strip_id) === String(s.id));
    const info = sc ? sc.holes.find((x) => String(x.hole_id) === String(h.id)) : null;
    const key = `h${h.id}`;
    const used = report && report.depths ? report.depths[key] : null;
    const actual = h.actual_depth_mm;
    return `
      <tr class="${hi === 0 ? 'group-start' : ''}" data-hole-row="${h.id}">
        <td class="name-cell">${esc(s.label || `挂条${s.seq || si + 1}`)}
          <br><span class="face-tag ${s.face}" style="display:inline-block;margin-top:3px">${faceCn(s.face)}</span></td>
        <td>孔${h.seq || hi + 1}</td>
        <td>${fmt(h.x_mm, 0)} , ${fmt(h.y_mm, 0)}</td>
        <td>Ø${fmt(h.diameter_mm, 1)}</td>
        <td class="depth-a">${info ? fmt(info.std_depth_mm) : '—'}</td>
        <td class="depth-b">${info && info.deep_depth_mm !== null && info.deep_depth_mm !== undefined ? fmt(info.deep_depth_mm) : '—'}</td>
        <td class="depth-used">${used !== null && used !== undefined ? fmt(used) : '—'}</td>
        <td>
          <input class="actual-input" type="number" min="0" step="0.1" data-actual-input="${h.id}"
                 value="${actual !== null && actual !== undefined ? actual : ''}" placeholder="未回填">
          ${h.actual_updated_at ? `<div class="hint" style="margin-top:2px">已测 ${esc(h.actual_updated_at)}</div>` : ''}
        </td>
        <td>
          <button type="button" class="btn btn-primary btn-mini btn-actual" data-hole="${h.id}">回填实测</button>
          <div class="row-msg" data-row-msg="${h.id}"></div>
        </td>
      </tr>`;
  }).join(''));

  // 最薄处明细
  if (report && report.points && report.points.length) {
    const minRes = report.min_residual_mm;
    critEl.innerHTML = report.points.map((pt, i) => {
      const thinnest = Math.abs(Number(pt.residual_mm) - Number(minRes)) < 1e-6;
      return `
      <div class="crit-item ${thinnest ? 'thinnest' : ''}">
        <span class="crit-kind ${pt.kind}">${pt.kind_cn}</span>
        <div>
          <div class="crit-label">${esc(pt.label)}${thinnest ? '<span class="crit-flag">最薄处</span>' : ''}</div>
          <div class="crit-formula">${esc(pt.formula)}</div>
        </div>
        <span class="crit-res">${fmt(pt.residual_mm, 2)} mm</span>
      </div>`;
    }).join('');
  } else {
    critEl.innerHTML = '<p class="muted">当前版本没有可计算的余厚点。</p>';
  }

  hint.textContent = isPreview
    ? '当前为手动勾选的预览结果（未落库）；点击「恢复系统最优选组」回到优化器推荐。'
    : '单选某根挂条的 A/B 搭配可即时预览整板最薄余厚；最终推荐以服务端枚举选优为准。';
}

async function onChoiceChange(stripId, idx) {
  if (!state.detail) return;
  state.viewChoice[String(stripId)] = idx;
  state.preview = true;
  try {
    const data = await api(`/api/boards/${state.detail.id}/evaluate`, {
      method: 'POST',
      body: { choices: state.viewChoice },
    });
    state.viewReport = data.report;
    renderPlan();
  } catch (err) {
    toast(err.message, 'error');
  }
}

/* ------------------------------------------------------------ 实测回填 */
async function backfillActual(holeId, inputEl) {
  const msgEl = document.querySelector(`[data-row-msg="${holeId}"]`);
  if (msgEl) msgEl.textContent = '';
  const raw = inputEl.value.trim();
  const depth = Number(raw);
  if (raw === '' || !Number.isFinite(depth) || depth <= 0) {
    if (msgEl) msgEl.textContent = '请输入大于 0 的实钻深度（mm）';
    return;
  }
  const btn = document.querySelector(`.btn-actual[data-hole="${holeId}"]`);
  if (btn) btn.disabled = true;
  try {
    const data = await api(`/api/holes/${holeId}/actual`, {
      method: 'POST', body: { depth_mm: depth },
    });
    if (data.feasible) {
      toast('实测已保存，旧表已停用并完成重排', 'ok');
    } else {
      toast('实测已保存，但新方案排不出，请查看红色提示', 'error');
    }
    await openBoard(state.detail.id);
  } catch (err) {
    if (err.data && err.data.code === 'ACTUAL_NOT_DEEPER') {
      if (msgEl) msgEl.textContent = err.data.error;
      toast(err.data.error, 'error');
    } else {
      if (msgEl) msgEl.textContent = err.message;
      toast(err.message, 'error');
    }
    if (btn) btn.disabled = false;
  }
}

/* ------------------------------------------------------------ 版本历史 */
function renderHistory(plans) {
  const el = $('planHistory');
  if (!plans.length) { el.innerHTML = '<p class="muted">暂无方案版本。</p>'; return; }
  el.innerHTML = plans.map((p) => `
    <div class="history-item clickable" data-plan-id="${p.id}">
      <div class="history-main">
        <span class="badge badge-${p.status}">v${p.version} · ${STATUS_CN[p.status] || p.status}</span>
        <b>${esc(SOURCE_CN[p.source] || p.source)}</b>
        <span class="hint">${esc(p.created_at)}</span>
        ${p.min_residual_mm !== null && p.min_residual_mm !== undefined
          ? `<span>最薄余厚 <b>${fmt(p.min_residual_mm, 2)}</b> mm</span>` : ''}
        ${p.retired_reason ? `<span class="hint">｜${esc(RETIRE_REASON_CN[p.retired_reason] || p.retired_reason)}</span>` : ''}
        <div class="history-msg">${esc(p.message || '')}</div>
      </div>
      <button type="button" class="btn btn-outline btn-mini">查看该表</button>
    </div>`).join('');
}

function renderAudits(audits) {
  const el = $('auditList');
  if (!audits.length) { el.innerHTML = '<p class="muted">还没有回填实钻深度。</p>'; return; }
  el.innerHTML = audits.map((a) => `
    <div class="audit-item">
      <div>
        <span class="audit-depth">${fmt(a.depth_mm, 2)} mm</span> 已回填
        ｜${esc(a.strip_label || '挂条')} · ${faceCn(a.face)}孔${a.hole_seq}
        ${a.old_depth_mm !== null && a.old_depth_mm !== undefined
          ? `<span class="audit-old">原记录 ${fmt(a.old_depth_mm, 2)} mm</span>` : '<span class="hint">首次记录</span>'}
        <span class="hint">｜${esc(a.created_at)}</span>
      </div>
    </div>`).join('');
}

async function viewPlan(planId) {
  try {
    const data = await api(`/api/plans/${planId}`);
    const p = data.plan;
    $('modalTitle').textContent = `方案 v${p.version} · ${STATUS_CN[p.status] || p.status}（${SOURCE_CN[p.source] || p.source}）`;
    let html = `<div class="alert alert-${p.status === 'infeasible' ? 'error' : 'ok'}">${esc(p.message || '')}</div>`;
    (p.combos || []).forEach((sc) => {
      const chosenIdx = Number((p.choice || {})[String(sc.strip_id)] ?? 0);
      html += `<h4>${esc(sc.label)} · ${faceCn(sc.face)}（快照选组：搭配 ${chosenIdx === 1 ? 'B 加深' : 'A 稳妥'}）</h4>
        <table class="mini-table"><thead><tr><th>孔</th><th>X (mm)</th><th>Y (mm)</th><th>孔径</th><th>搭配A限深</th><th>搭配B限深</th><th>快照采用</th></tr></thead><tbody>`;
      sc.holes.forEach((h) => {
        html += `<tr><td>孔${h.seq}</td><td>${fmt(h.x_mm, 0)}</td><td>${fmt(h.y_mm, 0)}</td>
          <td>Ø${fmt(h.diameter_mm, 1)}</td><td>${fmt(h.std_depth_mm)}</td><td>${fmt(h.deep_depth_mm)}</td>
          <td><b>${fmt(sc.combos[chosenIdx].depths[h.key])}</b></td></tr>`;
      });
      html += '</tbody></table>';
    });
    if (p.report && p.report.points) {
      html += '<h4>该表余厚明细（前 40 条）</h4><table class="mini-table"><thead><tr><th>类型</th><th>位置</th><th>算式</th><th>余厚 mm</th></tr></thead><tbody>';
      p.report.points.slice(0, 40).forEach((pt) => {
        html += `<tr><td>${esc(pt.kind_cn)}</td><td style="text-align:left">${esc(pt.label)}</td>
          <td>${esc(pt.formula)}</td><td><b>${fmt(pt.residual_mm, 2)}</b></td></tr>`;
      });
      html += '</tbody></table>';
    }
    if (p.diagnostics && p.diagnostics.length) {
      html += `<h4>无解原因</h4><ul>${p.diagnostics.map((d) => `<li>${esc(d)}</li>`).join('')}</ul>`;
    }
    $('modalBody').innerHTML = html;
    $('planModal').hidden = false;
  } catch (err) { toast(err.message, 'error'); }
}

/* ================================================================ 事件绑定 */
function wireEvents() {
  $('btnAddStrip').addEventListener('click', () => addStrip());
  $('btnResetForm').addEventListener('click', resetForm);
  $('btnFillDemo').addEventListener('click', () => { fillForm(DEMO_PAYLOAD); toast('已填入示例数据，可修改后保存'); });
  $('boardForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    const payload = collectForm();
    if (!payload) return;
    const btn = e.target.querySelector('button[type="submit"]');
    btn.disabled = true;
    try {
      const data = await api('/api/boards', { method: 'POST', body: payload });
      toast('展板已保存，限深方案已生成', 'ok');
      await loadBoards(data.board.id);
    } catch (err) {
      setFormErrors(err.data && err.data.errors ? err.data.errors : [err.message]);
    } finally { btn.disabled = false; }
  });

  $('stripEditor').addEventListener('click', (e) => {
    const segBtn = e.target.closest('.seg button');
    if (segBtn) {
      const card = e.target.closest('.strip-card');
      card.dataset.face = segBtn.dataset.face;
      card.classList.remove('front', 'back');
      card.classList.add(segBtn.dataset.face);
      card.querySelectorAll('.seg button').forEach((b) => {
        b.classList.toggle('active-front', b.dataset.face === 'front' && b === segBtn);
        b.classList.toggle('active-back', b.dataset.face === 'back' && b === segBtn);
      });
      return;
    }
    const rm = e.target.closest('.btn-remove-strip');
    if (rm) { rm.closest('.strip-card').remove(); renumberStrips(); }
  });

  $('boardList').addEventListener('click', (e) => {
    const item = e.target.closest('.board-item');
    if (item) openBoard(Number(item.dataset.board));
  });
  $('btnRefreshBoards').addEventListener('click', () => loadBoards());

  $('btnDemo').addEventListener('click', async () => {
    const btn = $('btnDemo');
    btn.disabled = true;
    try {
      const data = await api('/api/demo/boards', { method: 'POST' });
      toast('演示展板已创建：4 根挂条 / 8 孔，含正反投影重叠', 'ok');
      await loadBoards(data.board.id);
    } catch (err) { toast(err.message, 'error'); }
    finally { btn.disabled = false; }
  });

  $('btnRegen').addEventListener('click', async () => {
    if (!state.detail) return;
    const btn = $('btnRegen'); btn.disabled = true;
    try {
      const data = await api(`/api/boards/${state.detail.id}/plans`, { method: 'POST' });
      renderDetail(data.board);
      await loadBoards();
      toast(data.feasible ? '已按当前数据重新枚举选优' : '重排完成，但无可行方案', data.feasible ? 'ok' : 'error');
    } catch (err) { toast(err.message, 'error'); }
    finally { btn.disabled = false; }
  });

  $('btnRestoreBest').addEventListener('click', () => {
    if (!state.detail) return;
    state.viewChoice = { ...(state.plan.choice || {}) };
    state.viewReport = state.plan.report;
    state.preview = false;
    renderPlan();
    toast('已恢复服务端枚举的最优选组');
  });

  $('btnDeleteBoard').addEventListener('click', async () => {
    if (!state.detail) return;
    if (!window.confirm(`确定删除「${state.detail.name}」及其全部孔位、实测记录与方案版本？此操作不可恢复。`)) return;
    try {
      await api(`/api/boards/${state.detail.id}`, { method: 'DELETE' });
      state.detail = null; state.plan = null;
      $('workspace').hidden = true;
      $('emptyState').hidden = false;
      await loadBoards();
      toast('展板已删除');
    } catch (err) { toast(err.message, 'error'); }
  });

  $('stripChoices').addEventListener('change', (e) => {
    const radio = e.target.closest('input[type="radio"][data-strip]');
    if (radio) onChoiceChange(radio.dataset.strip, Number(radio.dataset.idx));
  });

  $('holeTableBody').addEventListener('click', (e) => {
    const btn = e.target.closest('.btn-actual');
    if (btn) {
      const id = btn.dataset.hole;
      const input = document.querySelector(`[data-actual-input="${id}"]`);
      backfillActual(id, input);
    }
  });
  $('holeTableBody').addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && e.target.matches('.actual-input')) {
      backfillActual(e.target.dataset.actualInput, e.target);
    }
  });

  $('planHistory').addEventListener('click', (e) => {
    const item = e.target.closest('.history-item');
    if (item) viewPlan(Number(item.dataset.planId));
  });

  const closeModal = () => { $('planModal').hidden = true; };
  $('btnCloseModal').addEventListener('click', closeModal);
  $('planModal').addEventListener('click', (e) => { if (e.target === $('planModal')) closeModal(); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeModal(); });
}

async function checkHealth() {
  const badge = $('healthBadge');
  try {
    const data = await api('/api/health');
    badge.textContent = `● 服务正常 · v${data.version}`;
    badge.className = 'badge badge-ok';
  } catch (_) {
    badge.textContent = '● 服务不可达';
    badge.className = 'badge badge-err';
  }
}

async function init() {
  wireEvents();
  resetForm();
  checkHealth();
  await loadBoards();
  const bid = new URLSearchParams(location.search).get('board');
  if (bid) await openBoard(Number(bid));
}

init();

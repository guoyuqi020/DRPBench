'use strict';
/* ======================================================================
   共享资源标注界面 · app.js（原生 JS，无构建步骤）
   分节（按 DESIGN.md §13）：
     1 util / storage / api          2 state（§6.1）
     3 loc / key 帮助函数             4 validate（§9 客户端校验镜像）+ canonicalText
     5 edit 原语（§6.3）             6 index（§6.2 派生索引）+ race 覆盖（§4.7）
     7 hints（§8）行文本推断          8 render.code（§4.4、§10 虚拟滚动）
     9 render.list / topbar / status 10 render.cards / races / todo
    11 popup（§4.6）                 12 卡片编辑 / 删除（§4.5）
    13 JSON 编辑器（§4.9）           14 actions：打开、保存、审阅、任务、撤销（§5、§6）
    15 键盘 / 事件 / 启动
   ====================================================================== */

/* ======================================================================
   1. 工具、本地存储、API
   ====================================================================== */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const clone = obj => structuredClone(obj);
const ROW_H = 22;
const PATH_PREFIX = 'DRPBench/';
const TOP_KEYS = ['reviewed', 'reviewed_at', 'share_list', 'reviewed_members', 'confirmed'];
const RESOURCE_KEYS = ['key', 'type', 'decl', 'impl', 'use'];
const USE_KEYS = ['line', 'op', 'type', 'level'];
const STORAGE_TYPES = ['global', 'static', 'escape_local'];
const ALL_TYPES = [...STORAGE_TYPES, 'heap'];
const OPS = ['R', 'W', 'A'];
const KEY_RE = /^[A-Za-z_$][A-Za-z0-9_$]*(\.[A-Za-z_$][A-Za-z0-9_$]*)*$/;
const TIME_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}/;
const LOC_RE = /^DRPBench\/(.+):(\d+)$/;

function esc(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
function icon(name, cls = '') {
  return `<svg class="ic${cls ? ' ' + cls : ''}" aria-hidden="true"><use href="#i-${name}"/></svg>`;
}
function debounce(fn, ms) {
  let t = null;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}
function fmtTime(ts) {
  if (ts == null) return '';
  const d = ts instanceof Date ? ts : new Date(ts * 1000);
  const p = n => String(n).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}`;
}
/* ISO 时间（changed_at / reviewed_at）→ 本地 "MM-DD HH:mm" */
function fmtIso(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d)) return String(iso);
  const p = n => String(n).padStart(2, '0');
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
function basename(p) { return String(p).split('/').pop(); }
function shorten(s, n = 28) {
  s = String(s);
  if (s.length <= n) return s;
  const head = Math.ceil((n - 1) / 2), tail = Math.floor((n - 1) / 2);
  return s.slice(0, head) + '…' + s.slice(s.length - tail);
}
function letterOf(pos) {  // pos 从 1 起：A..Z，然后 A1、B1…
  const i = pos - 1;
  const L = String.fromCharCode(65 + (i % 26));
  return i < 26 ? L : L + (Math.floor(i / 26));
}
function colorOf(pos) { return ((pos - 1) % 12) + 1; }
function htmlToText(html) {
  return html.replace(/<[^>]+>/g, '').replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&');
}
function reEscape(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'); }

/* 本地持久化（§6.9）：全部 try/catch，不保存任何标注数据 */
const store = {
  get(key, def) { try { const v = localStorage.getItem(key); return v == null ? def : JSON.parse(v); } catch (e) { return def; } },
  set(key, v) { try { localStorage.setItem(key, JSON.stringify(v)); } catch (e) { /* 忽略 */ } },
};

/* 所有请求：no-store，30 秒超时；失败抛 Error（带 status 与 payload） */
const API = {
  async request(method, url, body) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 30000);
    try {
      const r = await fetch(url, {
        method, cache: 'no-store', signal: ctrl.signal,
        headers: body ? { 'Content-Type': 'application/json' } : undefined,
        body: body ? JSON.stringify(body) : undefined,
      });
      let payload = null;
      try { payload = await r.json(); } catch (e) { /* 非 JSON 响应 */ }
      if (!r.ok || !payload || payload.ok === false) {
        const err = new Error(payload && payload.error ? payload.error : `HTTP ${r.status}`);
        err.status = r.status; err.payload = payload;
        throw err;
      }
      return payload;
    } catch (e) {
      if (e.name === 'AbortError') throw new Error('请求超时');
      if (e instanceof TypeError) throw new Error('无法连接服务端');
      throw e;
    } finally { clearTimeout(timer); }
  },
  get(url) { return this.request('GET', url); },
  put(url, body) { return this.request('PUT', url, body); },
  post(url, body) { return this.request('POST', url, body); },
};
const q = p => encodeURIComponent(p);

/* ======================================================================
   2. 状态（§6.1）
   ====================================================================== */
const state = {
  branch: null,
  units: [],
  unit: null,            // /api/unit 的响应（去掉 data）
  member: null,          // 当前成员路径
  data: null,            // 编辑中的 JSON 对象
  loadedShareList: null, // 打开/上次保存成功时的 share_list（冲突检测）
  savedShareList: null,  // 上次保存成功时的 share_list（计算 dirty）
  savedConfirmed: null, // 上次保存成功时的 confirmed（null = 文件里没有这个键）
  source: new Map(),     // 成员路径 → {lines, plain, nlines}
  list: { filter: 'all', search: '', collapsed: new Set(), suite: null,
          nextIncludeMissing: false, autoAdvance: true },
  view: { mode: 'code', focusKey: null, levelMax: 0, activeLine: null, scrollTop: 0, scrollLeft: 0, showConfirmed: false,
          collapsedRoots: new Set(), rightTab: 'resources', dirScroll: {} },
  popup: null,           // §4.6
  cardEdit: null,        // {resIdx, draft} 卡片编辑态
  cardDelete: null,      // 正在内联确认删除的资源
  serverErrors: [],      // PUT 被拒绝时服务端给出的错误（以服务端为准）
  json: null,            // {text, parse, errors, warnings, diff}
  undo: [], redo: [],
  save: { dirty: false, saving: false, phase: null, lastError: null },   // phase: check（并发检测）| put（请求中）
  job: null,             // 最近的提交任务
  jobPollTimer: null,
  pendingReviewJob: null,   // 标记审阅后的提交任务 id：结束后重新取审阅状态
  index: null,           // §6.2 派生索引
  modalOpen: false,
};
const settings = Object.assign({ nextIncludeMissing: false, autoAdvance: true }, store.get('sl.settings', {}));
state.list.nextIncludeMissing = !!settings.nextIncludeMissing;
state.list.autoAdvance = settings.autoAdvance !== false;
function saveSettings() {
  settings.nextIncludeMissing = state.list.nextIncludeMissing;
  settings.autoAdvance = state.list.autoAdvance;
  store.set('sl.settings', settings);
}

const isDirUnit = () => !!(state.unit && state.unit.dir_unit);
const resList = () => (state.data && state.data.share_list) || [];

/* ======================================================================
   3. 位置 / key 帮助函数（与 schema.py 一致）
   ====================================================================== */
function parseLoc(value) {
  const m = typeof value === 'string' ? value.match(LOC_RE) : null;
  return m ? { path: m[1], line: parseInt(m[2], 10) } : null;
}
function locOf(path, line) { return PATH_PREFIX + path + ':' + line; }
function keyLevel(key) { return String(key).split('.').length; }
function splitKey(key) { return typeof key === 'string' && KEY_RE.test(key) ? key.split('.') : []; }
function canonicalKey(expr) {
  return expr.replace(/\[[^\]]*\]/g, '').replace(/\s*->\s*/g, '.').replace(/\s*\.\s*/g, '.').trim();
}
/* 逐字移植 schema.direct_pattern */
function directPattern(key) {
  const parts = splitKey(key);
  if (!parts.length) return null;
  let pat = '(?<![\\w.$])' + reEscape(parts[0]) + '(?![\\w$])';
  for (const f of parts.slice(1)) {
    pat += '(?:\\s*(?:\\[[^\\]]*\\]|\\(|\\)|\\*))*\\s*(?:\\.|->)\\s*' + reEscape(f) + '(?![\\w$])';
  }
  return new RegExp(pat);
}
const patternCache = new Map();
function patternFor(key) {
  let p = patternCache.get(key);
  if (p === undefined) { p = directPattern(key); patternCache.set(key, p); }
  return p;
}
const normalizeTypes = types => {
  const out = STORAGE_TYPES.filter(t => types.includes(t));
  if (types.includes('heap')) out.push('heap');
  return out;
};
const normalizeOps = ops => OPS.filter(o => ops.includes(o));
/* = schema.code_only：去掉字符串和字符字面量（"%d" 里的 d 不算写出了名字 d） */
function codeOnly(line) {
  return String(line).replace(/"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])+'/g, '""');
}
/* 同步 SHA-1（UTF-8 文本 → 40 位十六进制）。待确认条目的 id 用它的前 12 位（= schema.todo_id） */
function sha1hex(text) {
  const bytes = new TextEncoder().encode(text);
  const l = bytes.length;
  const words = new Uint32Array((((l + 8) >> 6) + 1) * 16);
  for (let i = 0; i < l; i++) words[i >> 2] |= bytes[i] << (24 - (i % 4) * 8);
  words[l >> 2] |= 0x80 << (24 - (l % 4) * 8);
  words[words.length - 1] = (l * 8) >>> 0;
  let h0 = 0x67452301, h1 = 0xefcdab89, h2 = 0x98badcfe, h3 = 0x10325476, h4 = 0xc3d2e1f0;
  const w = new Uint32Array(80);
  const rotl = (x, n) => (x << n) | (x >>> (32 - n));
  for (let b = 0; b < words.length; b += 16) {
    for (let i = 0; i < 16; i++) w[i] = words[b + i];
    for (let i = 16; i < 80; i++) w[i] = rotl(w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16], 1);
    let a = h0, c = h1, d = h2, e = h3, f = h4;
    for (let i = 0; i < 80; i++) {
      const k = i < 20 ? 0x5a827999 : i < 40 ? 0x6ed9eba1 : i < 60 ? 0x8f1bbcdc : 0xca62c1d6;
      const t = (rotl(a, 5) + (i < 20 ? ((c & d) | (~c & e)) : i < 40 ? (c ^ d ^ e) : i < 60 ? ((c & d) | (c & e) | (d & e)) : (c ^ d ^ e)) + f + k + w[i]) | 0;
      f = e; e = d; d = rotl(c, 30); c = a; a = t;
    }
    h0 = (h0 + a) | 0; h1 = (h1 + c) | 0; h2 = (h2 + d) | 0; h3 = (h3 + e) | 0; h4 = (h4 + f) | 0;
  }
  return [h0, h1, h2, h3, h4].map(x => (x >>> 0).toString(16).padStart(8, '0')).join('');
}
const todoId = (kind, text) => kind + ':' + sha1hex(text).slice(0, 12);
/* 已确认条目（存放在单元 JSON 的 confirmed 列表里） */
const confirmedList = () => (state.data && Array.isArray(state.data.confirmed)) ? state.data.confirmed : [];
const confirmedSet = () => new Set(confirmedList());
/* Python 的字符串排序按码点；id 都是 ASCII，但保持一致 */
const codepointSort = (a, b) => { const A = Array.from(a), B = Array.from(b); for (let i = 0; i < Math.min(A.length, B.length); i++) if (A[i] !== B[i]) return A[i] < B[i] ? -1 : 1; return A.length - B.length; };
const isSortedUnique = arr => { for (let i = 1; i < arr.length; i++) if (!(codepointSort(arr[i - 1], arr[i]) < 0)) return false; return true; };
const normConfirmed = x => (Array.isArray(x) && x.length ? JSON.stringify(x) : '');   // 缺键与 [] 视为相同
/* 写入 confirmed：去重、按码点排序。文件原本没有这个键且结果为空时不加键 */
function setConfirmed(list) {
  const s = Array.from(new Set(list.filter(x => typeof x === 'string'))).sort(codepointSort);
  if (s.length || 'confirmed' in state.data) state.data.confirmed = s;
}

/* ======================================================================
   4. 客户端校验镜像（§9）与 canonical 文本
   ====================================================================== */
/* ctx = {members: [path], nlines: {path: n}, plain: {path: [text]}}
   nlines / plain 只包含已加载源码的成员；未加载的成员跳过行范围与文本检查（服务端会补上）。 */
function validateData(data, ctx) {
  const errors = [], warnings = [];
  const members = ctx.members || [];
  const inUnit = p => members.includes(p);
  const checkLine = (value, what, tag, unitOnly) => {
    const loc = parseLoc(value);
    if (!loc) { errors.push(`${tag}：${what}：位置格式错误（应为 DRPBench/<路径>:<行号>），实际为 ${JSON.stringify(value)}`); return null; }
    if (!inUnit(loc.path)) {
      if (unitOnly) errors.push(`${tag}：${what}：${loc.path} 不是本单元的成员`);
      return loc;
    }
    const n = ctx.nlines[loc.path];
    if (n != null && !(loc.line >= 1 && loc.line <= n)) errors.push(`${tag}：${what}：行 ${loc.line} 超出范围（${basename(loc.path)} 共 ${n} 行）`);
    return loc;
  };
  if (!data || typeof data !== 'object' || Array.isArray(data)) return { errors: ['顶层必须是对象'], warnings };
  for (const k of Object.keys(data)) if (!TOP_KEYS.includes(k)) errors.push(`顶层未知键 ${k}`);
  for (const k of ['reviewed', 'reviewed_at', 'share_list']) if (!(k in data)) errors.push(`缺少顶层键 ${k}`);
  if (typeof data.reviewed !== 'boolean') errors.push('reviewed 必须是 true 或 false');
  const ra = data.reviewed_at ?? null;
  if (ra !== null && !(typeof ra === 'string' && TIME_RE.test(ra))) errors.push('reviewed_at 必须为 null 或 ISO 8601 时间');
  const conf = data.confirmed ?? null;
  if (conf != null) {
    if (!Array.isArray(conf) || !conf.every(c => typeof c === 'string')) errors.push('confirmed 必须是字符串列表');
    else if (new Set(conf).size !== conf.length || !isSortedUnique(conf)) errors.push('confirmed 必须去重并排序');
  }
  const rm = data.reviewed_members ?? null;
  if (rm !== null) {
    if (typeof rm !== 'object' || Array.isArray(rm)) errors.push('reviewed_members 必须是对象');
    else for (const [m, t] of Object.entries(rm)) {
      if (!inUnit(m)) errors.push(`reviewed_members：${m} 不是本单元的成员`);
      if (!(typeof t === 'string' && TIME_RE.test(t))) errors.push(`reviewed_members[${m}] 必须是 ISO 8601 时间`);
    }
  }
  const shareList = data.share_list;
  if (!Array.isArray(shareList)) { errors.push('share_list 必须是数组'); return { errors, warnings }; }
  const keys = new Set(shareList.filter(r => r && typeof r === 'object').map(r => r.key));
  const seen = new Set();
  shareList.forEach((res, i) => {
    let tag = `资源 ${i}`;
    if (!res || typeof res !== 'object' || Array.isArray(res)) { errors.push(`${tag}：必须是对象`); return; }
    for (const k of RESOURCE_KEYS) if (!(k in res)) errors.push(`${tag}：缺少键 ${k}`);
    for (const k of Object.keys(res)) if (!RESOURCE_KEYS.includes(k)) errors.push(`${tag}：未知键 ${k}`);
    const key = res.key;
    if (!(typeof key === 'string' && key.trim())) { errors.push(`${tag}：key 必须是非空字符串`); return; }
    tag = `资源 ${key}`;
    if (!KEY_RE.test(key)) { errors.push(`${tag}：key 必须形如 name 或 name.field（-> 写成 .）`); return; }
    const types = res.type;
    if (!(Array.isArray(types) && types.length && types.every(t => ALL_TYPES.includes(t)))) { errors.push(`${tag}：type 必须是 global/static/escape_local 之一，可加 heap，且 heap 在后`); return; }
    if (types.filter(t => STORAGE_TYPES.includes(t)).length !== 1) errors.push(`${tag}：type 必须恰好包含 global/static/escape_local 之一`);
    if (JSON.stringify(types) !== JSON.stringify(normalizeTypes(types))) errors.push(`${tag}：type 顺序必须为 ${normalizeTypes(types).join('/')}`);
    if (key.includes('.') && !keys.has(key.slice(0, key.lastIndexOf('.')))) errors.push(`字段资源 ${key} 需要父资源 ${key.slice(0, key.lastIndexOf('.'))}`);
    const ident = key + '|' + (res.decl ?? '');
    if (seen.has(ident)) errors.push(`资源 ${key}（声明 ${res.decl ?? 'null'}）重复`);
    seen.add(ident);
    const decl = res.decl ?? null;
    if (decl !== null) {
      if (typeof decl !== 'string') errors.push(`${tag}：decl 必须是位置字符串或 null`);
      else {
        const loc = parseLoc(decl);
        if (!loc) errors.push(`${tag}：decl：位置格式错误：${decl}`);
        else if (loc.line < 1) errors.push(`${tag}：decl：行 ${loc.line} 超出范围`);
        else if (ctx.nlines[loc.path] != null && loc.line > ctx.nlines[loc.path]) errors.push(`${tag}：decl：行 ${loc.line} 超出范围（${basename(loc.path)} 共 ${ctx.nlines[loc.path]} 行）`);
        /* decl 指向仓库内其他文件时，文件是否存在只能由服务端检查 */
      }
    }
    const impl = res.impl ?? null;
    if (impl !== null) {
      if (typeof impl !== 'string') errors.push(`${tag}：impl 必须是位置字符串或 null`);
      else checkLine(impl, 'impl', tag, true);
    }
    const uses = res.use;
    if (!Array.isArray(uses)) { errors.push(`${tag}：use 必须是数组`); return; }
    const level = keyLevel(key);
    const lines = new Set();
    const pat = patternFor(key);
    uses.forEach((u, j) => {
      const utag = `${key} use[${j}]`;
      if (!u || typeof u !== 'object' || Array.isArray(u)) { errors.push(`${utag}：必须是对象`); return; }
      for (const k of USE_KEYS) if (!(k in u)) errors.push(`${utag}：缺少键 ${k}`);
      for (const k of Object.keys(u)) if (!USE_KEYS.includes(k)) errors.push(`${utag}：未知键 ${k}`);
      let loc = null;
      if (typeof u.line !== 'string') errors.push(`${utag}：line 必须是位置字符串`);
      else {
        loc = checkLine(u.line, 'line', utag, true);
        if (lines.has(u.line)) errors.push(`${utag}：重复的使用行 ${basename(u.line)}`);
        lines.add(u.line);
      }
      const ops = u.op;
      if (!(Array.isArray(ops) && ops.length && ops.every(o => OPS.includes(o))) || typeof u.op !== 'object') errors.push(`${utag}：op 必须是 R/W/A 组成的非空列表`);
      else if (new Set(ops).size !== ops.length || JSON.stringify(ops) !== JSON.stringify(normalizeOps(ops))) errors.push(`${utag}：op 必须去重并按 R、W、A 顺序排列`);
      if (!['direct', 'indirect'].includes(u.type)) errors.push(`${utag}：type 必须是 direct 或 indirect`);
      const lv = u.level;
      if (!(typeof lv === 'number' && Number.isInteger(lv) && lv >= 1)) errors.push(`${utag}：level 必须是正整数`);
      else if (lv !== level) errors.push(`${utag}：level 必须为 ${level}（key ${key} 的层数）`);
      /* 警告：direct/indirect 与源码是否写出 key（需要该成员的源码）。与 validate.py 一致：
         先去掉字符串/字符字面量（schema.code_only）；根名与单元内某个局部变量/参数同名时
         （hints.names 中 kind 为 local/param），不报「indirect 但写出了 key」 */
      if (loc && pat && ctx.plain[loc.path]) {
        const text = codeOnly(ctx.plain[loc.path][loc.line - 1] ?? '');
        const collides = ctx.localNames && ctx.localNames.has(key.split('.')[0]);
        if (u.type === 'direct' && !pat.test(text)) warnings.push(`${key}：第 ${loc.line} 行标为 direct，但该行没有写出 key`);
        else if (u.type === 'indirect' && pat.test(text) && !collides) warnings.push(`${key}：第 ${loc.line} 行标为 indirect，但该行写出了 key`);
      }
    });
  });
  return { errors, warnings };
}
/* 与 schema.canonical_text 一致：键顺序固定，每条 use 一行，数组元素间为 ", "（同 json.dumps） */
function canonicalText(data) {
  const s = v => JSON.stringify(v === undefined ? null : v);
  const arr = a => '[' + (a || []).map(s).join(', ') + ']';
  const useText = u => '{' + USE_KEYS.map(k => `${s(k)}: ${k === 'op' ? arr(u[k]) : s(u[k])}`).join(', ') + '}';
  let out = '{\n';
  const head = [`  "reviewed": ${s(data.reviewed)}`, `  "reviewed_at": ${s(data.reviewed_at)}`];
  if ('reviewed_members' in data) {
    const rm = data.reviewed_members || {};
    head.push('  "reviewed_members": {' + Object.keys(rm).sort().map(k => `${s(k)}: ${s(rm[k])}`).join(', ') + '}');
  }
  if ('confirmed' in data) head.push('  "confirmed": [' + (data.confirmed || []).map(s).join(', ') + ']');
  out += head.join(',\n');
  const list = data.share_list || [];
  if (!list.length) return out + ',\n  "share_list": []\n}';
  out += ',\n  "share_list": [\n';
  const blocks = list.map(res => {
    const lines = ['    {'];
    for (const k of ['key', 'type', 'decl', 'impl']) lines.push(`      ${s(k)}: ${k === 'type' ? arr(res[k]) : s(res[k])},`);
    lines.push('      "use": [');
    if (res.use && res.use.length) lines.push(res.use.map(u => '        ' + useText(u)).join(',\n'));
    lines.push('      ]', '    }');
    return lines.join('\n');
  });
  return out + blocks.join(',\n') + '\n  ]\n}';
}
/* = schema.sort_data：只用于 JSON 文本输出，不改动内存中的顺序 */
function sortedCopy(data) {
  const d = clone(data);
  for (const res of d.share_list) if (Array.isArray(res.use)) res.use.sort((a, b) => {
    const la = parseLoc(a.line), lb = parseLoc(b.line);
    if (la && lb) return la.path < lb.path ? -1 : la.path > lb.path ? 1 : la.line - lb.line;
    return a.line < b.line ? -1 : a.line > b.line ? 1 : 0;   // 位置格式错误时按字符串排
  });
  d.share_list.sort((a, b) => {
    const da = a.decl || '', db = b.decl || '';
    return da < db ? -1 : da > db ? 1 : a.key < b.key ? -1 : a.key > b.key ? 1 : 0;
  });
  return d;
}
/* 行级差异条数（LCS），用于「与界面数据比较」 */
function diffLineCount(a, b) {
  const A = a.split('\n'), B = b.split('\n');
  if (A.length * B.length > 4e6) return A.length === B.length && a === b ? 0 : Math.abs(A.length - B.length) || 1;
  const n = A.length, m = B.length;
  let prev = new Array(m + 1).fill(0);
  for (let i = 1; i <= n; i++) {
    const cur = new Array(m + 1).fill(0);
    for (let j = 1; j <= m; j++) cur[j] = A[i - 1] === B[j - 1] ? prev[j - 1] + 1 : Math.max(prev[j], cur[j - 1]);
    prev = cur;
  }
  return n + m - 2 * prev[m];
}

/* ======================================================================
   5. 编辑原语（§6.3）：所有修改都经过它们，与 schema.py 保持一致
   ====================================================================== */
function addUse(res, lineLoc, ops, useType) {
  ops = normalizeOps(ops);
  if (!ops.length) return;
  const level = keyLevel(res.key);
  for (const u of res.use) {
    if (u.line === lineLoc && (u.level ?? 1) === level) {
      u.op = normalizeOps([...u.op, ...ops]);
      if (useType === 'direct') u.type = 'direct';
      return;
    }
  }
  res.use.push({ line: lineLoc, op: ops, type: useType, level });
}
function removeUse(res, lineLoc) {
  const before = res.use.length;
  res.use = res.use.filter(u => u.line !== lineLoc);
  return res.use.length !== before;
}
function newResource(key, types, decl, impl) {
  return { key, type: normalizeTypes(types), decl: decl ?? null, impl: impl ?? null, use: [] };
}
/* 资源及其后代字段：按显示树的归属判断，而不是只按 key 前缀——
   同名（key 相同、decl 不同）的资源各有各的字段，不能一起删 / 一起改名 */
function resourceGroup(resIdx) {
  const idx = state.index;
  const out = new Set([resIdx]);
  if (!idx || !idx.key[resIdx]) return out;
  const key = idx.key[resIdx];
  const root = idx.rootIdx[resIdx] == null ? resIdx : idx.rootIdx[resIdx];
  for (const i of idx.children.get(root) || []) {
    if (i !== resIdx && typeof idx.key[i] === 'string' && idx.key[i].startsWith(key + '.')) out.add(i);
  }
  return out;
}
/* 删除资源及其全部后代字段资源（按身份，不碰同名资源） */
function deleteResource(resIdx) {
  const group = resourceGroup(resIdx);
  state.data.share_list = state.data.share_list.filter((_, i) => !group.has(i));
}
/* 改 key，同时改后代前缀（只改本资源及其后代） */
function renameKey(resIdx, newKey) {
  const group = resourceGroup(resIdx);
  const list = resList();
  const old = list[resIdx].key;
  for (const i of group) {
    const r = list[i];
    r.key = i === resIdx ? newKey : newKey + r.key.slice(old.length);
  }
  for (const i of group) for (const u of list[i].use) u.level = keyLevel(list[i].key);
}
/* 撤销栈（§6.4）：快照包含 share_list 和 confirmed（确认/撤销确认也是一个撤销步骤；confirmed 为 null 表示文件里没有这个键） */
function snapshot() { return { list: clone(state.data.share_list), confirmed: 'confirmed' in state.data ? clone(state.data.confirmed) : null }; }
function applySnapshot(snap) {
  state.data.share_list = clone(snap.list);
  if (snap.confirmed == null) delete state.data.confirmed; else state.data.confirmed = clone(snap.confirmed);
}
function pushUndo(label, before) {
  state.undo.push({ label, before, after: snapshot() });
  if (state.undo.length > 100) state.undo.shift();
  state.redo = [];
  state.serverErrors = [];   // 数据已改动，重新以客户端校验为准
}
function undo() {
  const step = state.undo.pop();
  if (!step) return;
  state.redo.push(step);
  applySnapshot(step.before);
  afterEdit('undo');
}
function redo() {
  const step = state.redo.pop();
  if (!step) return;
  state.undo.push(step);
  applySnapshot(step.after);
  afterEdit('redo');
}
/* 任何 share_list 变化之后：关闭弹层（含 DOM）、重建索引并重绘 */
function afterEdit() {
  state.popup = null;
  popupEl.hidden = true;
  popupEl.innerHTML = '';
  state.cardEdit = null;
  state.cardDelete = null;
  rebuild();
  renderAll();
}
/* ======================================================================
   6. 派生索引（§6.2）：每次 data 变化后重建，渲染只读索引
   ====================================================================== */
/* 与 schema.sort_data 相同的顺序（资源按 decl、key；use 按位置）下的文本，用于比较两组 share_list 是否相同 */
function sameShareList(a, b) {
  if (a === b) return true;
  if (!a || !b || a.length !== b.length) return false;
  return canonicalText({ reviewed: false, reviewed_at: null, share_list: a }) === canonicalText({ reviewed: false, reviewed_at: null, share_list: b })
    || canonicalText(sortedCopy({ reviewed: false, reviewed_at: null, share_list: a })) === canonicalText(sortedCopy({ reviewed: false, reviewed_at: null, share_list: b }));
}
function rebuild() {
  state.index = buildIndex();
  /* dirty：share_list 不同，或 confirmed 与上次保存时不同（缺键与 [] 视为相同） */
  state.save.dirty = !sameShareList(state.data.share_list, state.savedShareList) || normConfirmed(state.data.confirmed) !== normConfirmed(state.savedConfirmed);
  /* 焦点资源已被删除/改名时取消选中，避免整页变淡 */
  const fk = state.view.focusKey;
  if (fk != null && !state.index.keyToIdx.has(fk)) state.view.focusKey = null;
}
const hintsOf = member => (state.unit && state.unit.hints && state.unit.hints[member]) || null;

/* race 覆盖判定 = validate._label_matches / _has_use（逐字移植，2026-12 版）：
   - 相等，或一方是另一方的字段路径（data.shared.a 对 data），或资源 key 以标签的各段结尾；
   - 标签用了源码里不存在的名字时（ts->data 对应 t->data，或堆节点字段名 next 对应 q.head.next），
     仅当标签的根名不是本单元的资源：资源的字段路径（根之后的部分）等于标签的字段路径，
     或资源 key 以 "." + 标签字段路径 结尾（描述性标签，如 slot.next 对应 c.slots.next） */
function labelMatches(resourceKey, labelKey, roots) {
  if (typeof resourceKey !== 'string' || typeof labelKey !== 'string') return false;
  if (resourceKey === labelKey || labelKey.startsWith(resourceKey + '.') || resourceKey.startsWith(labelKey + '.')) return true;
  const parts = labelKey.split('.');
  const rk = resourceKey.split('.');
  if (rk.length >= parts.length && JSON.stringify(rk.slice(rk.length - parts.length)) === JSON.stringify(parts)) return true;
  if (roots.has(parts[0])) return false;
  const tail = parts.slice(1).join('.');
  return JSON.stringify(rk.slice(1)) === JSON.stringify(parts.slice(1)) || (tail.length > 0 && resourceKey.endsWith('.' + tail));
}
function hasUseAt(idx, key, member, line) {
  const entries = idx.useIndex.get(member + '|' + line);
  if (!entries) return false;
  return entries.some(e => labelMatches(idx.key[e.resIdx], key, idx.rootNames));
}
/* 与某条 race 的 key 相匹配的资源（存在性判断、覆盖方式说明） */
function resourcesForLabel(idx, labelKey) {
  return idx.order.filter(i => labelMatches(idx.key[i], labelKey, idx.rootNames));
}

function buildIndex() {
  const list = resList();
  const n = list.length;
  const member = state.member;
  const unit = state.unit || { members: [], races: [], hints: {}, notes: [], warnings: [] };
  const idx = {
    n, key: new Array(n), order: [], pos: new Array(n), letter: [], color: [], level: [], isField: [],
    rootIdx: new Array(n).fill(null), declLine: [], declLoc: [], keyToIdx: new Map(), byKeyLine: new Map(),
    usesByLine: new Map(), declByLine: new Map(), useIndex: new Map(), otherUses: [], opStats: [],
    raceByLine: new Map(), raceStatus: [], flagsByLine: new Map(),
    toConfirm: { errors: [], aUses: [], notes: [], warnings: [], flags: [] },
  };
  list.forEach((res, i) => {
    const key = res.key;
    idx.key[i] = key;
    idx.level[i] = keyLevel(key);
    idx.isField[i] = idx.level[i] > 1;
    const decl = parseLoc(res.decl), impl = parseLoc(res.impl);
    idx.declLoc[i] = { decl, impl };
    idx.declLine[i] = decl ? decl.line : Infinity;
    if (!idx.keyToIdx.has(key)) idx.keyToIdx.set(key, []);
    idx.keyToIdx.get(key).push(i);
    idx.byKeyLine.set(key + '|' + (res.decl ?? ''), i);
    const st = { R: 0, W: 0, A: 0 };
    for (const u of res.use || []) {
      const loc = parseLoc(u.line);
      if (!loc) continue;
      (u.op || []).forEach(o => { if (st[o] != null) st[o]++; });
      const entry = { resIdx: i, op: u.op || [], type: u.type, level: u.level };
      const k = loc.path + '|' + loc.line;
      if (!idx.useIndex.has(k)) idx.useIndex.set(k, []);
      idx.useIndex.get(k).push(entry);
      if (loc.path === member) {
        if (!idx.usesByLine.has(loc.line)) idx.usesByLine.set(loc.line, []);
        idx.usesByLine.get(loc.line).push(entry);
      } else {
        (idx.otherUses[i] = idx.otherUses[i] || []).push({ path: loc.path, line: loc.line, op: u.op || [], type: u.type });
      }
      if ((u.op || []).includes('A')) idx.toConfirm.aUses.push({ resIdx: i, op: u.op, type: u.type, loc });
    }
    idx.opStats[i] = st;
    if (decl && decl.path === member) {
      if (!idx.declByLine.has(decl.line)) idx.declByLine.set(decl.line, []);
      idx.declByLine.get(decl.line).push({ resIdx: i, decl: true, impl: !!impl && impl.path === member && impl.line === decl.line });
    }
    if (impl && impl.path === member) {
      if (!idx.declByLine.has(impl.line)) idx.declByLine.set(impl.line, []);
      const arr = idx.declByLine.get(impl.line);
      const hit = arr.find(e => e.resIdx === i);
      if (hit) hit.impl = true; else arr.push({ resIdx: i, decl: false, impl: true });
    }
  });
  /* 显示顺序（§4.5）：根按 (decl 行升序, null 最后, key)，字段紧跟其后按 (level, key) */
  const byLevelKey = (a, b) => idx.level[a] - idx.level[b] || (idx.key[a] < idx.key[b] ? -1 : idx.key[a] > idx.key[b] ? 1 : 0);
  const roots = list.map((_, i) => i).filter(i => !idx.isField[i]);
  roots.sort((a, b) => idx.declLine[a] - idx.declLine[b] || (idx.key[a] < idx.key[b] ? -1 : idx.key[a] > idx.key[b] ? 1 : 0));
  const placed = new Set();
  const children = new Map();
  for (const r of roots) {
    idx.order.push(r); placed.add(r);
    const kids = list.map((_, i) => i).filter(i => !placed.has(i) && i !== r && idx.isField[i] && idx.key[i].startsWith(idx.key[r] + '.'));
    kids.sort(byLevelKey);
    children.set(r, kids);
    for (const k of kids) { idx.rootIdx[k] = r; placed.add(k); idx.order.push(k); }
  }
  /* 父资源缺失的字段资源（校验错误）：按 (level, key) 追加到最后 */
  list.map((_, i) => i).filter(i => !placed.has(i)).sort(byLevelKey).forEach(i => idx.order.push(i));
  idx.children = children;
  idx.rootNames = new Set(idx.key.filter(k => typeof k === 'string').map(k => k.split('.')[0]));
  idx.order.forEach((resIdx, p) => {
    idx.pos[resIdx] = p;
    idx.letter[resIdx] = letterOf(p + 1);
    idx.color[resIdx] = colorOf(p + 1);
  });
  /* race 状态（§4.7）与按行索引 */
  const races = unit.races || [];
  races.forEach((race, k) => {
    const matching = resourcesForLabel(idx, race.key);
    const status = { key: race.key, exists: matching.length > 0, sides: {}, covered: true };
    for (const side of ['A', 'B']) {
      const lines = (race[side] || []).map(line => {
        const covered = hasUseAt(idx, race.key, race.file, line);
        if (race.file === member) {
          if (!idx.raceByLine.has(line)) idx.raceByLine.set(line, []);
          idx.raceByLine.get(line).push({ raceIdx: k, side, covered });
        }
        /* 覆盖方式：该行上与标签匹配的资源的使用点 */
        let how = null;
        const entries = idx.useIndex.get(race.file + '|' + line) || [];
        const hit = entries.find(e => labelMatches(idx.key[e.resIdx], race.key, idx.rootNames));
        if (hit) how = { letter: idx.letter[hit.resIdx], key: idx.key[hit.resIdx], op: hit.op, type: hit.type };
        return { line, covered, how };
      });
      const sideCovered = lines.some(l => l.covered);
      status.sides[side] = { lines, covered: sideCovered };
      if (!sideCovered) status.covered = false;
    }
    idx.raceStatus.push(status);
  });
  for (const [line, arr] of idx.raceByLine) arr.covered = arr.some(a => a.covered);
  /* 预分析 flags（当前成员的按行显示小点） */
  for (const m of unit.members || []) {
    const h = hintsOf(m);
    if (!h || !Array.isArray(h.flags)) continue;
    for (const f of h.flags) {
      idx.toConfirm.flags.push({ member: m, line: f.line, kind: f.kind, detail: f.detail });
      if (m === member) {
        if (!idx.flagsByLine.has(f.line)) idx.flagsByLine.set(f.line, []);
        idx.flagsByLine.get(f.line).push(f);
      }
    }
  }
  idx.toConfirm.notes = unit.notes || [];
  /* 客户端校验镜像 + 待确认清单（含确认状态） */
  const ctx = validationCtx();
  const v = validateData(state.data, ctx);
  /* 服务端错误（打开时的 /api/unit 或 PUT 被拒绝）与客户端错误一起阻止保存；
     数量相同时视为同一批问题，只显示中文的客户端版本 */
  const serverErrs = state.serverErrors || [];
  idx.serverErrors = serverErrs.length && serverErrs.length !== v.errors.length ? serverErrs : [];
  idx.clientErrors = [...v.errors, ...idx.serverErrors];
  idx.clientWarnings = v.warnings;
  idx.toConfirm = buildTodo(idx, unit, v, statusWarnings(races, idx.raceStatus), serverErrs);
  return idx;
}
/* 解析校验警告文本，用来配对"同一件事"的客户端版本（中文）与服务端版本（英文） */
function parseClientWarning(text) {
  let m;
  if ((m = text.match(/^(\S+?)：第 (\d+) 行标为/))) return { key: m[1], line: +m[2] };
  if ((m = text.match(/^race GT 未覆盖：(.+?)（([AB]) 侧）第 ([\d, ]+) 行/))) return { race: m[1], side: m[2], lines: m[3].split(/,\s*/).map(Number).sort() };
  return null;
}
function parseServerWarning(text) {
  let m;
  if ((m = text.match(/^(\S+): line (\S+?):(\d+) is marked/))) return { key: m[1], file: m[2], line: +m[3] };
  if ((m = text.match(/^race GT not covered: (.+) \(([AB])\) at any of (\S+):\[(.*?)\]/))) return { race: m[1], side: m[2], file: m[3], lines: m[4].split(/,\s*/).map(Number).sort() };
  return null;
}
function sameWarning(pc, ps) {
  if (!pc || !ps) return false;
  if (pc.key) return pc.key === ps.key && pc.line === ps.line && (!ps.file || (state.unit.members.find(p => basename(p) === ps.file) || state.member) === state.member);
  if (pc.race) return pc.race === ps.race && pc.side === ps.side && JSON.stringify(pc.lines) === JSON.stringify(ps.lines);
  return false;
}
/* 待确认清单（§4.8）：四个分组 + 错误，每项带稳定 id 与确认状态。
   - A 类使用点从当前数据算（id = A:<key>@<line>），新加的 A 使用点立即算待确认；
   - 分析备注 / 预分析 flags / 服务端校验警告来自 unit.todo（带 id）；旧服务端没有 todo 时退回旧数据、不提供确认；
   - 客户端镜像的校验警告与 race 未覆盖：id = W: + 文本 SHA-1 前 12 位（= schema.todo_id），
     与服务端关于同一资源同一行的警告互为"孪生"：确认一个同时确认另一个，否则列表角标（按服务端计数）不会消失。 */
function buildTodo(idx, unit, v, raceWarnings, serverErrs) {
  const conf = confirmedSet();
  const raw = idx.toConfirm;
  const t = { supported: !!unit.todo, errors: [], aUses: [], notes: [], warnings: [], serverWarnings: [], flags: [], pending: 0, byGroup: {}, anyConfirmed: false };
  t.errors = [...v.errors.filter(e => !serverErrs.includes(e)).map(text => ({ text })), ...serverErrs.map(text => ({ text, server: true }))];
  t.aUses = raw.aUses.map(a => {
    const id = 'A:' + idx.key[a.resIdx] + '@' + locOf(a.loc.path, a.loc.line);
    return { ...a, id, confirmed: conf.has(id) };
  });
  const srcNotes = unit.todo ? (unit.todo.notes || []) : (raw.notes || []).map(n => ({ ...n, id: null }));
  t.notes = srcNotes.map(n => ({ ...n, id: n.id ?? null, confirmed: !!(n.id && conf.has(n.id)) }));
  const srcFlags = unit.todo ? (unit.todo.flags || []) : raw.flags.map(f => ({ id: null, file: f.member, line: f.line, kind: f.kind, detail: f.detail }));
  t.flags = srcFlags.map(f => ({ ...f, id: f.id ?? null, confirmed: !!(f.id && conf.has(f.id)) }));
  const clientItems = [...v.warnings, ...raceWarnings.map(w => w.text)].map(text => ({ id: todoId('W', text), text, client: true, twins: [], hidden: false }));
  const serverSrc = unit.todo ? (unit.todo.warnings || []).map(w => ({ id: w.id ?? null, text: w.text })) : (unit.warnings || []).map(text => ({ id: null, text }));
  const serverItems = serverSrc.map(w => ({ ...w, client: false, twins: [], hidden: false }));
  for (const s of serverItems) {
    if (s.id == null) continue;
    const ps = parseServerWarning(s.text);
    const c = clientItems.find(ci => sameWarning(parseClientWarning(ci.text), ps));
    if (c) { c.twins.push(s.id); s.twins.push(c.id); s.hidden = true; }   // 服务端版本由客户端版本代表显示
  }
  const mark = it => ({ ...it, confirmed: it.id != null && (conf.has(it.id) || it.twins.some(x => conf.has(x))) });
  t.warnings = [...clientItems, ...serverItems.filter(s => !s.hidden)].map(mark);
  t.serverWarnings = serverItems.map(mark);
  t.byGroup = { errors: t.errors.length, a: t.aUses.filter(x => !x.confirmed).length, notes: t.notes.filter(x => !x.confirmed).length, warnings: t.warnings.filter(x => !x.confirmed).length, flags: t.flags.filter(x => !x.confirmed).length };
  t.pending = Object.values(t.byGroup).reduce((a, b) => a + b, 0);
  t.anyConfirmed = [...t.aUses, ...t.notes, ...t.warnings, ...t.serverWarnings, ...t.flags].some(x => x.confirmed);
  return t;
}
/* 校验上下文：行数用 /api/unit 的 nlines（未加载源码的成员也能查行范围），源码文本只对已加载的成员 */
function validationCtx() {
  const ctx = { members: state.unit ? state.unit.members : [], nlines: Object.assign({}, (state.unit && state.unit.nlines) || {}), plain: {}, localNames: new Set() };
  for (const [path, src] of state.source) { ctx.nlines[path] = src.nlines; ctx.plain[path] = src.plain; }
  for (const m of ctx.members) {
    const h = hintsOf(m);
    if (!h || !h.names) continue;
    for (const [name, entries] of Object.entries(h.names)) if (Array.isArray(entries) && entries.some(e => e && (e.kind === 'local' || e.kind === 'param'))) ctx.localNames.add(name);
  }
  return ctx;
}
function statusWarnings(races, status) {
  const out = [];
  races.forEach((race, k) => {
    for (const side of ['A', 'B']) {
      if (status[k].sides[side].covered) continue;
      out.push({ race, side, text: `race GT 未覆盖：${race.shared_variable}（${side} 侧）第 ${status[k].sides[side].lines.map(l => l.line).join(', ')} 行` });
    }
  });
  return out;
}
/* ======================================================================
   7. hints（§8）：行文本推断 op / type / decl，行内标识符
   ====================================================================== */
const ID_CLASSES = ['n', 'nf', 'nn', 'nc'];
const TOKEN_RE = /<span class="(\w+)">([^<]*)<\/span>|([^<]+)/g;
const tokenCache = new Map();  // member|line → tokens
/* 把 pygments 片段拆成 token 序列 {cls, txt}（txt 保持 HTML 转义） */
function tokenizeLine(member, n) {
  const k = member + '|' + n;
  let toks = tokenCache.get(k);
  if (toks) return toks;
  const src = state.source.get(member);
  const html = (src && src.lines[n - 1]) || '';
  toks = [];
  TOKEN_RE.lastIndex = 0;
  let m;
  while ((m = TOKEN_RE.exec(html))) toks.push(m[3] !== undefined ? { cls: '', txt: m[3] } : { cls: m[1], txt: m[2] });
  if (tokenCache.size > 4000) tokenCache.clear();
  tokenCache.set(k, toks);
  return toks;
}
const isIdentTok = t => ID_CLASSES.includes(t.cls) && /^[A-Za-z_]\w*$/.test(htmlToText(t.txt));
const isCommentTok = t => ['c1', 'cm', 'cp', 'cpf'].includes(t.cls);
/* 行内标识符（去掉注释、字符串、sizeof(...)），按出现顺序 */
function lineIdents(member, n) {
  const toks = tokenizeLine(member, n);
  const out = [];
  let skipDepth = 0, parens = 0;
  for (let i = 0; i < toks.length; i++) {
    const t = toks[i];
    if (isCommentTok(t) || t.cls === 's' || t.cls === 'sc' || t.cls === 'sd' || t.cls === 's2' || t.cls === 'se') continue;
    if (!skipDepth && (t.cls === 'k' && /^(sizeof|_Alignof)$/.test(t.txt)) && toks[i + 1] && toks[i + 1].txt === '(') { skipDepth = 1; parens = 0; i++; continue; }
    if (skipDepth) {
      if (t.txt === '(') parens++;
      else if (t.txt === ')') { if (parens === 0) skipDepth = 0; else parens--; }
      continue;
    }
    if (isIdentTok(t)) out.push({ name: htmlToText(t.txt), i });
  }
  return out;
}
/* 去掉注释、字符串、字符字面量、sizeof(...)（括号配对），保持长度 */
function stripCode(text) {
  const blank = m => ' '.repeat(m.length);
  let out = text.replace(/\/\*.*?\*\//g, blank).replace(/\/\/.*$/m, blank);
  out = out.replace(/"(?:\\.|[^"\\\n])*"/g, blank).replace(/'(?:\\.|[^'\\\n])*'/g, blank);
  const re = /\b(?:sizeof|_Alignof)\s*\(/g;
  let m;
  while ((m = re.exec(out))) {
    let depth = 1, j = m.index + m[0].length;
    while (j < out.length && depth > 0) { if (out[j] === '(') depth++; else if (out[j] === ')') depth--; j++; }
    out = out.slice(0, m.index) + ' '.repeat(j - m.index) + out.slice(j);
    re.lastIndex = m.index;
  }
  return out;
}
/* 向右跳过 [...]、->x、.x、)、空白，返回剩余文本（T2 的扫描） */
function skipAccessTail(F) {
  let j = 0;
  while (j < F.length) {
    const rest = F.slice(j);
    let mm;
    if (/^\s+/.test(rest)) { j += rest.match(/^\s+/)[0].length; continue; }
    if (rest[0] === '[') { let d = 0, k = 0; for (; k < rest.length; k++) { if (rest[k] === '[') d++; else if (rest[k] === ']') { d--; if (!d) break; } } j += k + 1; continue; }
    if ((mm = rest.match(/^(->|\.)\s*[A-Za-z_]\w*/))) { j += mm[0].length; continue; }
    if (rest[0] === ')') { j += 1; continue; }
    break;
  }
  return { after: F.slice(j), before: F.slice(0, j) };
}
/* §8.2：行文本推断 op。对根名的每次出现判断，多次出现取并集 */
function inferOps(plainText, key) {
  const text = stripCode(plainText);
  const root = key.split('.')[0];
  const fieldPat = key.includes('.') ? patternFor(key) : null;
  const ops = new Set();
  let heap = false;
  const re = new RegExp('(?<![\\w$])' + reEscape(root) + '(?![\\w$])', 'g');
  let m;
  while ((m = re.exec(text))) {
    const i = m.index;
    if (fieldPat && !fieldPat.test(text)) { ops.add('R'); continue; }   // 字段路径没写出来：只能按读指针处理
    const P = text.slice(0, i), F = text.slice(i + root.length);
    let lineOps = null;
    if (/&\s*$/.test(P)) lineOps = ['A'];                                   // T1
    else if (/^(\+\+|--)/.test(F) || /(\+\+|--)\s*$/.test(P)) lineOps = ['R', 'W'];  // T3
    if (!lineOps) {                                                         // T2 / T4
      const { after, before } = skipAccessTail(F);
      if (/^=(?!=)/.test(after)) {
        lineOps = /([+\-*/%&|^]|<<|>>)\s*$/.test(before) ? ['R', 'W'] : ['W'];
        if (/^=\s*(\w+\s*\()?\s*(malloc|calloc|realloc)\s*\(/.test(after)) heap = true;  // T7
      } else if (/^(==|!=|<=|>=)/.test(after)) lineOps = ['R'];
      else if (/^(\+\+|--)/.test(after)) lineOps = ['R', 'W'];
    }
    if (!lineOps) lineOps = ['R'];                                          // T8
    /* T5：同步 API 的参数列表里有该名字（可带 &）→ R+W */
    const syncRe = /\b(?:pthread_(?:mutex_lock|mutex_unlock|cond_wait|cond_signal|cond_broadcast|barrier_wait|rwlock_(?:rdlock|wrlock|unlock))|sem_(?:wait|post))\s*\(/g;
    let sm;
    while ((sm = syncRe.exec(text))) {
      const args = text.slice(sm.index + sm[0].length);
      const close = args.indexOf(')');
      const inside = close < 0 ? args : args.slice(0, close);
      if (new RegExp('&\\s*' + reEscape(root) + '(?![\\w$])').test(inside)) { lineOps = ['R', 'W']; break; }
    }
    /* T6：经指针写入的库函数的第一个参数 → W */
    const writeRe = new RegExp('\\b(?:strcpy|strncpy|strcat|memcpy|memmove|memset|snprintf|sprintf)\\s*\\(\\s*&?' + reEscape(root) + '(?![\\w$])');
    if (writeRe.test(text)) lineOps = ['W'];
    lineOps.forEach(o => ops.add(o));
  }
  if (!ops.size) ops.add('R');
  return { ops: normalizeOps([...ops]), heap };
}
/* §8.3：没有 hints 时在源码里找声明行（维护大括号深度），结果按 key 缓存 */
const declCache = new Map();
function inferDecl(member, name) {
  const k = member + '|' + name;
  if (declCache.has(k)) return declCache.get(k);
  const src = state.source.get(member);
  const res = { kind: null, line: null, impl: null, heap: false, sync: false };
  if (src) {
    let depth = 0;
    const esc = reEscape(name);
    const fileRe = new RegExp(`^(static\\s+)?[\\w\\s\\*]+?\\b${esc}\\s*(\\[[^\\]]*\\])?\\s*(=[^;]*)?;`);
    const externRe = new RegExp(`^(extern\\s+)?[\\w\\s\\*]+?\\b${esc}\\s*(\\[[^\\]]*\\])?\\s*;`);
    const localRe = new RegExp(`[\\w\\s\\*]+?\\b${esc}\\s*(\\[[^\\]]*\\])?\\s*(=[^;]*)?;`);
    const heapRe = new RegExp(`\\b${esc}\\s*=\\s*(\\w+\\s*\\()?\\s*(malloc|calloc|realloc)\\s*\\(`);
    src.plain.forEach((text, i) => {
      const t = stripCode(text).trim();
      if (heapRe.test(text)) res.heap = true;
      if (depth === 0 && res.kind === null) {
        let m;
        if ((m = t.match(fileRe))) { res.kind = m[1] ? 'static' : 'global'; res.line = i + 1; }
        else if ((m = t.match(externRe))) { res.kind = m[1] ? 'global' : 'global'; res.line = i + 1; res.extern = true; }
      } else if (depth > 0 && res.kind === null && localRe.test(t) && !/^\s*(return|if|while|for)\b/.test(t)) {
        res.kind = 'local'; res.line = i + 1; res.local = true;
      }
      if (res.kind && !res.local && res.extern && !res.impl && depth === 0 && !/^extern\b/.test(t) && fileRe.test(t) && res.line !== i + 1) res.impl = i + 1;
      for (const ch of t) { if (ch === '{') depth++; else if (ch === '}') depth--; }
    });
    if (res.kind === 'global' && !res.extern) res.impl = res.line;
    if (res.kind === 'static') res.impl = res.line;
    if (res.kind === 'local') res.impl = res.line;
    res.sync = /\b(pthread_mutex_t|pthread_cond_t|sem_t|pthread_barrier_t|pthread_rwlock_t)\b/.test(res.line ? src.plain[res.line - 1] : '');
  }
  declCache.set(k, res);
  return res;
}
/* 候选的 type/decl/impl/op/访问方式预填（§4.6 表） */
function prefillFor(idx, member, line, key, source, existingUse, access) {
  const h = hintsOf(member);
  const resIdxs = idx.keyToIdx.get(key) || [];
  const res = resIdxs.length ? resList()[resIdxs[0]] : null;
  const names = h && h.names ? (h.names[key] || []) : [];
  const hintName = names.find(e => e.kind !== 'param') || names[0] || null;
  const plain = (state.source.get(member) || { plain: [] }).plain[line - 1] || '';
  const out = { key, types: new Set(), decl: '', impl: '', ops: new Set(), access: access || 'direct', reason: '', heap: false };
  if (existingUse) {
    out.types = new Set(res.type);
    out.decl = locText(res.decl); out.impl = locText(res.impl);
    out.ops = new Set(existingUse.op); out.access = existingUse.type;
    out.reason = `已有使用点：你之前标注为 ${existingUse.op.join(', ')}（${existingUse.type}）`;
    return out;
  }
  if (source === 'access') {
    const acc = access;  // {op, direct}
    out.ops = new Set(acc.op); out.access = acc.direct ? 'direct' : 'indirect';
    out.reason = `symtool 预分析 access：${key}@${line} = ${acc.op.join(', ')}（${out.access}）`;
  } else {
    const inf = inferOps(plain, key);
    out.ops = new Set(inf.ops); out.heap = inf.heap;
    if (!access) out.access = patternFor(key) && patternFor(key).test(stripCode(plain)) ? 'direct' : 'indirect';
    out.reason = `${h ? '预分析没有该行的 access 记录，按行文本推断' : '无预分析数据，按行文本推断'}：${key.split('.')[0]} ${describeOccurrence(plain, key)} → ${inf.ops.join(', ')}`;
  }
  if (res) { out.types = new Set(res.type); out.decl = locText(res.decl); out.impl = locText(res.impl); out.reason += `；沿用资源 ${key} 的 type / decl`; }
  else if (hintName) {
    const kind = hintName.kind;
    if (kind === 'global') out.types.add('global');
    else if (kind === 'static') out.types.add('static');
    else out.types.add('escape_local');
    out.decl = String(hintName.line); out.impl = String(hintName.line);
    if (hintName.ptr && /malloc|calloc|realloc/.test(plain)) out.types.add('heap');
    out.reason += `；预分析变量清单：${kind}，第 ${hintName.line} 行`;
    if (hintName.sync) out.reason += '；同步对象';
  } else {
    const d = inferDecl(member, key.split('.')[0]);
    if (d.kind === 'global') out.types.add('global');
    else if (d.kind === 'static') out.types.add('static');
    else out.types.add('escape_local');
    if (d.line) { out.decl = String(d.line); out.impl = d.impl ? String(d.impl) : ''; }
    if (d.heap || out.heap) out.types.add('heap');
    if (d.kind === 'local') out.reason += `；局部变量（第 ${d.line ?? '?'} 行），请确认是否逃逸`;
    else if (d.kind) out.reason += `；声明于第 ${d.line} 行（${d.kind === 'static' ? 'static' : '文件作用域'}）→ ${d.kind}`;
    else out.reason += '；未找到声明，decl 留空';
    if (d.sync) out.reason += '；同步对象';
  }
  if (h && Array.isArray(h.flags) && h.flags.some(f => f.line === line)) {
    const f = h.flags.find(f => f.line === line);
    out.reason += `；预分析提示：${FLAG_TEXT[f.kind] || f.kind}`;
  }
  const raceHit = (state.unit.races || []).find(r => r.file === member && (r.A.includes(line) || r.B.includes(line)));
  if (raceHit) out.reason += `；race GT：${raceHit.shared_variable} 的 ${raceHit.A.includes(line) ? 'A' : 'B'} 侧候选行`;
  if (key.includes('.')) out.reason += `；字段资源 ${key}：父资源 ${key.slice(0, key.lastIndexOf('.'))} ${idx.keyToIdx.has(key.slice(0, key.lastIndexOf('.'))) ? '已存在' : '不存在'}，level = ${keyLevel(key)}`;
  return out;
}
function describeOccurrence(plain, key) {
  const root = key.split('.')[0];
  const text = stripCode(plain);
  const i = text.search(new RegExp('(?<![\\w$])' + reEscape(root) + '(?![\\w$])'));
  if (i < 0) return '未直接出现';
  const F = text.slice(i + root.length);
  if (/^=\s*(\w+\s*\()?\s*(malloc|calloc|realloc)/.test(skipAccessTail(F).after)) return '被赋予分配函数的结果';
  if (/^(\+\+|--)/.test(F) || /(\+\+|--)\s*$/.test(text.slice(0, i))) return '位于 ++/--';
  if (/^=(?!=)/.test(skipAccessTail(F).after)) return '位于 = 左侧';
  return '作为右值读取';
}
const locText = v => { const l = parseLoc(v); return l ? (l.path === state.member ? String(l.line) : l.path + ':' + l.line) : ''; };
const FLAG_TEXT = {
  deref_through_field: '经字段解引用', double_deref: '二级解引用', pointer_from_call: '函数返回的指针',
  pointer_from_member: '结构体成员取得的指针', local_addr_stored: '局部变量地址被存储',
  unknown_start_routine: '未知线程入口', deref_passed_as_pointer: '经指针参数解引用',
  no_pointee: '没有可指向的对象', field_decl_unknown: '字段类型不在仓库中',
};
/* ======================================================================
   8. 代码区渲染（§4.4）+ 虚拟滚动（§10）
   ====================================================================== */
const codeBody = $('#codeBody'), codeScroll = $('#codeScroll');
const lineEls = new Map();      // 已在 DOM 中的行：行号 → 元素
const linePool = [];            // 回收的行元素（上限 400）
let spacerTop = null, spacerBottom = null, scrollRaf = 0;
const visible = resIdx => state.view.levelMax === 0 || state.index.level[resIdx] <= state.view.levelMax;
const currentSource = () => state.source.get(state.member);

function initCodeBody() {
  for (const el of lineEls.values()) { if (linePool.length < 400) linePool.push(el); }
  lineEls.clear();
  codeBody.innerHTML = '';
  spacerTop = document.createElement('div'); spacerTop.className = 'spacer';
  spacerBottom = document.createElement('div'); spacerBottom.className = 'spacer';
  codeBody.append(spacerTop, spacerBottom);
}
function windowRange() {
  const src = currentSource();
  const st = codeScroll.scrollTop, h = codeScroll.clientHeight || 400;
  const first = Math.max(1, Math.floor(st / ROW_H) + 1 - 15);
  const last = Math.min(src.nlines, Math.ceil((st + h) / ROW_H) + 15);
  return [first, Math.max(first, last)];
}
/* 数据变化后：清空窗口内的行并重建。短文件清空的瞬间滚动高度为 0，scrollTop 会被钳到 0，所以先记住再恢复 */
function rerenderWindow() {
  const st = codeScroll.scrollTop, sl = codeScroll.scrollLeft;
  for (const el of lineEls.values()) { if (linePool.length < 400) linePool.push(el); }
  lineEls.clear();
  codeBody.querySelectorAll('.line').forEach(el => el.remove());
  updateWindow();
  if (codeScroll.scrollTop !== st || codeScroll.scrollLeft !== sl) {
    codeScroll.scrollTop = st;
    codeScroll.scrollLeft = sl;
    updateWindow();
  }
}
function updateWindow() {
  const src = currentSource();
  if (!src || !spacerTop) return;
  const [first, last] = windowRange();
  for (const [n, el] of Array.from(lineEls)) {
    if (n < first || n > last) { el.remove(); lineEls.delete(n); if (linePool.length < 400) linePool.push(el); }
  }
  let anchor = spacerTop;
  for (let n = first; n <= last; n++) {
    let el = lineEls.get(n);
    if (!el) { el = buildLine(n); lineEls.set(n, el); }
    if (anchor.nextSibling !== el) anchor.after(el);
    anchor = el;
  }
  spacerTop.style.height = (first - 1) * ROW_H + 'px';
  spacerBottom.style.height = Math.max(0, (src.nlines - last) * ROW_H) + 'px';
  if (anchor.nextSibling !== spacerBottom) anchor.after(spacerBottom);
}
function refreshLine(n) {
  const el = lineEls.get(n);
  if (!el) return;
  const fresh = buildLine(n);
  el.replaceWith(fresh);
  lineEls.set(n, fresh);
}
const segTitle = u => `${state.index.letter[u.resIdx]} ${state.index.key[u.resIdx]} · ${u.op.join(' ')} · ${u.type}`;
function chipHtml(u) {
  const idx = state.index;
  return `<span class="chip-op res-${idx.color[u.resIdx]}${u.type === 'indirect' ? ' ind' : ''}" data-res="${u.resIdx}" data-line="${u.lineNo ?? ''}" title="${esc(segTitle(u))}"><span class="lt">${idx.letter[u.resIdx]}</span>${u.op.join('')}</span>`;
}
function raceTitle(entries) {
  return entries.map(e => {
    const race = state.unit.races[e.raceIdx];
    return `race GT：${race.shared_variable}（key ${race.key}）· ${e.side} 侧候选行 · ${e.covered ? '已覆盖：' + coveredHow(state.index, e.raceIdx, e.side, state.view.activeLine) : '未覆盖'}`;
  }).join('\n');
}
function coveredHow(idx, k, side, line) {
  const st = idx.raceStatus[k].sides[side];
  const hit = st.lines.find(l => l.covered && l.how) || st.lines[0];
  return hit && hit.how ? `${hit.how.key} 在第 ${hit.line} 行有 ${hit.how.op.join(' ')}（${hit.how.type}）` : '无使用点';
}
/* 每行只有一个 lbar / tag 的声明行：取显示序号最小的资源的颜色 */
function buildLine(n) {
  const idx = state.index;
  const active = state.view.activeLine === n;
  const fk = state.view.focusKey, fIdx = fk != null ? (idx.keyToIdx.get(fk) || [])[0] : null;
  const uses = (idx.usesByLine.get(n) || []).filter(u => visible(u.resIdx)).map(u => ({ ...u, lineNo: n }));
  const decls = (idx.declByLine.get(n) || []).filter(d => visible(d.resIdx));
  const el = linePool.pop() || document.createElement('div');
  el.className = 'line';
  el.dataset.line = n;
  el.removeAttribute('style');
  if (active) el.classList.add('active');
  if (fIdx != null && (uses.some(u => u.resIdx === fIdx) || decls.some(d => d.resIdx === fIdx))) el.classList.add('has-focus');
  if (decls.length) {
    const c = idx.color[decls[0].resIdx];
    el.style.setProperty('--line-bg', active ? `color-mix(in srgb, var(--res-${c}) 10%, var(--sel))` : `color-mix(in srgb, var(--res-${c}) 10%, var(--code-bg))`);
  } else if (active) el.style.setProperty('--line-bg', 'var(--sel)');
  let html = `<button class="g-ln num" data-ln="${n}" title="第 ${n} 行：点击打开行级提示">${n}</button>`;
  html += `<span class="g-op">${uses.slice(0, 2).map(chipHtml).join('')}${uses.length > 2 ? `<span class="chip-op more" data-more="1" title="${esc(uses.map(segTitle).join('\n'))}">+${uses.length - 2}</span>` : ''}</span>`;
  const race = idx.raceByLine.get(n), flags = idx.flagsByLine.get(n);
  if (race) html += `<span class="g-race${race.covered ? '' : ' uncovered'}" title="${esc(raceTitle(race))}"><span class="flagbox">${icon(race.covered ? 'flagf' : 'flag', 'sm')}</span></span>`;
  else if (flags) html += `<span class="g-race" title="预分析在这里有不确定的访问：${esc(flags.map(f => (FLAG_TEXT[f.kind] || f.kind) + (f.detail ? ' · ' + shorten(f.detail, 120) : '')).join('；'))}"><span class="dot"></span></span>`;
  else html += '<span class="g-race"></span>';
  const src = currentSource();
  let code = src.lines[n - 1] || '';
  code = markTokens(n, code, uses);
  let tag = '', bar = '';
  if (decls.length) {
    const letters = decls.map(d => idx.letter[d.resIdx]);
    const kinds = Array.from(new Set(decls.map(d => d.decl && d.impl ? '声明/定义' : d.decl ? '声明' : '定义')));
    const how = Array.from(new Set(decls.map(d => d.decl && d.impl ? '声明 = 定义' : d.decl ? '声明' : '定义')));
    tag = `<span class="tag res-${idx.color[decls[0].resIdx]}${decls.length > 1 ? ' many' : ''}" data-lt="${letters.join('')}" title="${esc(letters.map((L, i) => `${L} ${idx.key[decls[i].resIdx]} · ${how[i] || how[0]} · 第 ${n} 行`).join('\n'))}">${kinds.join('、')}</span>`;
    bar = `<span class="lbar">${decls.map(d => `<i class="res-${idx.color[d.resIdx]}"></i>`).join('')}</span>`;
  }
  const segs = uses.map(u => `<i class="res-${idx.color[u.resIdx]}${u.type === 'indirect' ? ' ind' : ''}" title="${esc(segTitle(u))}"></i>`).join('');
  html += `<code class="code">${code}${tag}<span class="useg">${segs}</span></code>${bar}`;
  el.innerHTML = html;
  return el;
}
/* token 标记（§4.4）：把写出 direct 使用点资源路径的标识符链包成 <mark class="tok"> */
function markTokens(n, html, uses) {
  if (!uses.some(u => u.type === 'direct')) return html;
  const idx = state.index;
  const directKeys = new Map();
  for (const u of uses) if (u.type === 'direct' && !directKeys.has(idx.key[u.resIdx])) directKeys.set(idx.key[u.resIdx], u.resIdx);
  if (!directKeys.size) return html;
  const toks = tokenizeLine(state.member, n);
  if (!toks.length || toks.every(t => t.cls === 'w' || isCommentTok(t))) return html;
  const sig = [];
  toks.forEach((t, i) => { if (t.cls !== 'w' && t.txt.trim()) sig.push(i); });
  const marks = new Map();          // token 下标 → resIdx
  const inChain = new Set();
  const skipPair = (k, open, close) => {  // sig[k] 是 open：返回匹配 close 在 sig 中的下标
    let d = 0;
    for (; k < sig.length; k++) { const tx = toks[sig[k]].txt; if (tx === open) d++; else if (tx === close) { d--; if (!d) return k; } }
    return sig.length;
  };
  let sizeofEnd = -1, sizeofParen = 0;
  for (let s = 0; s < sig.length; s++) {
    const i = sig[s], t = toks[i];
    if (s < sizeofEnd) { if (t.txt === '(') sizeofParen++; else if (t.txt === ')') { sizeofParen--; if (!sizeofParen) sizeofEnd = -1; } continue; }
    if (isCommentTok(t)) continue;
    if (t.cls === 'k' && /^(sizeof|_Alignof)$/.test(t.txt) && toks[sig[s + 1]] && toks[sig[s + 1]].txt === '(') { sizeofEnd = sig.length; sizeofParen = 0; continue; }
    if (!isIdentTok(t) || inChain.has(i)) continue;
    /* 标识符链：ident (->x | .x | [...] | (...) | ) )* */
    const chain = [i];
    let path = htmlToText(t.txt);
    let k = s + 1;
    while (k < sig.length) {
      const tk = toks[sig[k]], nx = toks[sig[k + 1]];
      if (tk.txt === '[') { k = skipPair(k, '[', ']') + 1; continue; }
      if (tk.txt === '(') { k = skipPair(k, '(', ')') + 1; continue; }
      if (tk.txt === ')') { k++; continue; }
      if ((tk.cls === 'o' && tk.txt === '-&gt;') || (tk.cls === 'p' && tk.txt === '.')) {
        if (nx && isIdentTok(nx)) { chain.push(sig[k + 1]); path += '.' + htmlToText(nx.txt); k += 2; continue; }
      }
      break;
    }
    chain.forEach(ci => inChain.add(ci));
    const parts = path.split('.');
    let shorter = false, full = null;
    for (let p = 1; p <= parts.length; p++) {
      const r = directKeys.get(parts.slice(0, p).join('.'));
      if (r == null) continue;
      marks.set(chain[p - 1], r);
      if (p < parts.length) shorter = true; else full = r;
    }
    if (full != null && !shorter) for (const ci of chain) marks.set(ci, full);   // 整链同一资源色
  }
  if (!marks.size) return html;
  return toks.map((t, i) => {
    const raw = t.cls ? `<span class="${t.cls}">${t.txt}</span>` : t.txt;
    return marks.has(i) ? `<mark class="tok res-${idx.color[marks.get(i)]}">${raw}</mark>` : raw;
  }).join('');
}
/* 滚动：rAF 合并后更新窗口 */
codeScroll.addEventListener('scroll', () => {
  if (scrollRaf) return;
  scrollRaf = requestAnimationFrame(() => { scrollRaf = 0; updateWindow(); });
});
codeScroll.addEventListener('scroll', () => { state.view.scrollTop = codeScroll.scrollTop; state.view.scrollLeft = codeScroll.scrollLeft; });
/* 跳转：先滚，再设活动行（§10） */
function jumpToLine(n, activate = true) {
  if (!currentSource()) return;
  n = Math.max(1, Math.min(currentSource().nlines, n | 0));
  codeScroll.scrollTop = Math.max(0, (n - 5) * ROW_H);
  requestAnimationFrame(() => {
    updateWindow();
    if (activate) setActiveLine(n);
  });
}
function setActiveLine(n, opts = {}) {
  const prev = state.view.activeLine;
  if (prev === n && !opts.force) return;
  state.view.activeLine = n;
  if (prev != null) refreshLine(prev);
  if (n != null) refreshLine(n);
  renderStatus();
}
/* 焦点资源变化：只切换已渲染行的 has-focus */
function applyFocusClasses() {
  const idx = state.index;
  const fk = state.view.focusKey;
  codeBody.classList.toggle('focus', fk != null);
  const fIdx = fk != null ? (idx.keyToIdx.get(fk) || [])[0] : null;
  for (const [n, el] of lineEls) {
    const on = fIdx != null && ((idx.usesByLine.get(n) || []).some(u => u.resIdx === fIdx) || (idx.declByLine.get(n) || []).some(d => d.resIdx === fIdx));
    el.classList.toggle('has-focus', on);
  }
}
/* 选区 → 行范围：按矩形几何位置反查（兼容虚拟滚动）。矩形是视口坐标，先换算到内容坐标再比行 */
function selectionLines(range) {
  const sr = codeScroll.getBoundingClientRect();
  const st = codeScroll.scrollTop;
  let lo = Infinity, hi = -Infinity;
  for (const r of range.getClientRects()) {
    if (r.width === 0 && r.height === 0) continue;
    if (r.bottom < sr.top || r.top > sr.bottom) continue;          // 完全在可视区外
    const top = r.top - sr.top + st, bottom = r.bottom - sr.top + st;
    const a = Math.max(1, Math.floor(top / ROW_H) + 1), b = Math.floor(Math.max(top, bottom - 1) / ROW_H) + 1;
    lo = Math.min(lo, a); hi = Math.max(hi, b);
  }
  return lo <= hi ? [lo, hi] : null;
}
function lineRect(n) {
  return { top: codeScroll.offsetTop + (n - 1) * ROW_H - codeScroll.scrollTop, bottom: codeScroll.offsetTop + n * ROW_H - codeScroll.scrollTop };
}
function plainLine(n) { return (currentSource() || { plain: [] }).plain[n - 1] || ''; }

/* ======================================================================
   9. 文件列表 / 顶栏 / 状态栏
   ====================================================================== */
function unitWarnings(u) {
  if (u.warnings != null) return u.warnings;
  return 0;  // 服务端仍在计算
}
function unitHasWarnings(u) {
  return unitWarnings(u) > 0 || u.uncertain > 0 || u.a_uses > 0 || u.races_covered < u.races;
}
/* 列表行的待确认数：服务端给的 todo（不含已确认）；旧服务端没有 todo 时按三项之和 */
function unitTodoCount(u) { return u.todo != null ? u.todo : u.uncertain + u.a_uses + unitWarnings(u); }
function suitesOf() {
  const out = new Map();
  for (const u of state.units) { if (!out.has(u.suite)) out.set(u.suite, []); out.get(u.suite).push(u); }
  return out;
}
function unitMatchesFilter(u, f) {
  switch (f) {
    case 'reviewed': return u.reviewed;
    case 'unreviewed': return !u.reviewed;
    case 'warnings': return unitHasWarnings(u);
    case 'races': return u.races > 0;
    default: return true;
  }
}
function unitMatchesSearch(u, s) {
  if (!s) return true;
  s = s.toLowerCase();
  return u.json.toLowerCase().includes(s) || u.members.some(m => basename(m).toLowerCase().includes(s));
}
function currentUnitSummary() { return state.unit ? state.units.find(u => u.json === state.unit.unit) : null; }

function renderSuitesBar() {
  const suites = suitesOf();
  const cur = state.unit ? (currentUnitSummary() || {}).suite : null;
  $('#suites').innerHTML = [...suites].map(([name, us]) => {
    const r = us.filter(u => u.reviewed).length, races = us.reduce((a, u) => a + u.races, 0), todo = us.reduce((a, u) => a + unitTodoCount(u), 0), st = us.filter(u => u.reviewed_stale).length;
    return `<div class="seg${name === cur ? ' active' : ''}" style="flex:${us.length}" data-suite="${esc(name)}" title="${esc(name)} · 已审阅 ${r} / ${us.length}${st ? `（${st} 个审阅后有改动）` : ''} · race ${races} · 待确认 ${todo} · 点击：在列表中定位并把「下一个未审阅」限定到该套件（再点一次取消）"><i style="width:${(r / us.length * 100).toFixed(1)}%"></i></div>`;
  }).join('');
}
function renderProgress() {
  const n = state.units.length, r = state.units.filter(u => u.reviewed).length, gen = state.units.filter(u => u.exists).length;
  const stale = state.units.filter(u => u.reviewed_stale).length;
  $('#progressLabel').innerHTML = `已审阅 <b>${r}</b> / ${n}<small>已生成 ${gen}${stale ? ` · 审阅后有改动 ${stale}` : ''}</small>`;
  $('#progressBar').title = `已审阅 ${r} / ${n}${stale ? ` · ${stale} 个审阅之后被改动过，不再计入` : ''}`;
  $('#progressBar > i').style.width = (n ? r / n * 100 : 0) + '%';
  renderScope();
}
/* 套件范围（点击套件进度条 / 面包屑后生效）：只影响「下一个未审阅」的候选范围，带可见的清除按钮 */
function renderScope() {
  const row = $('#scopeRow'), suite = state.list.suite;
  row.hidden = !suite;
  $('#scopeName').textContent = suite ? `套件 ${suite}` : '';
  const n = nextUnreviewedTargets().length;
  $('.next-unreviewed .cnt').textContent = n;
  $('.next-unreviewed').title = suite ? `在 ${suite} 套件中找下一个未审阅（共 ${n} 个）` : `在全部单元中找下一个未审阅（共 ${n} 个）`;
}
function setSuiteScope(name) {
  state.list.suite = state.list.suite === name ? null : name;   // 再次点击同一套件：取消范围
  renderScope();
  locateSuite(name);
}
function rowHtml(u) {
  const cur = state.unit && state.unit.unit === u.json;
  /* reviewed / reviewed_stale 来自 /api/units（已按"审阅后是否被改动"判定）：审阅后有改动的行既不是绿色也未审阅的空心圆，而是琥珀色警示 */
  const reviewed = !!u.reviewed, stale = !!u.reviewed_stale, partial = u.dir_unit && !u.reviewed && u.reviewed_members.length > 0;
  const st = reviewed ? icon('check') : stale ? icon('warn') : partial ? icon('half') : icon('circle');
  const name = u.dir_unit ? `${basename(u.suite)}/<small>${u.members.length} 个文件 · ${u.reviewed_members.length}/${u.members.length}</small>` : esc(basename(u.members[0]));
  let badges = '';
  if (u.races) badges += `<span class="badge race" title="${u.races} 条 race 标注（已覆盖 ${u.races_covered}）">${icon('flag', 'sm')}${u.races}</span>`;
  const todo = unitTodoCount(u);
  if (todo) badges += `<span class="badge warn" title="待确认 ${todo} 条（A 类使用点 ${u.a_uses} · 分析备注 ${u.uncertain} · 校验警告 ${unitWarnings(u)}）">!${todo}</span>`;
  if (!u.exists) badges += `<span class="badge missing">未生成</span>`;
  const cls = ['row', reviewed ? 'reviewed' : '', stale ? 'stale' : '', partial ? 'partial' : '', cur ? 'active' : '', u.exists ? '' : 'missing'].join(' ');
  const staleNote = stale ? ` · 审阅之后有改动${u.changed_at ? '（' + fmtIso(u.changed_at) + '）' : ''}，不再算已审阅；重新标记即可` : '';
  return `<div class="${cls}" data-json="${esc(u.json)}" title="${esc(u.json)}${u.dir_unit ? ` · 目录单元：${u.members.length} 个 .c 共用一个 JSON，共 ${u.lines.toLocaleString()} 行` : ` · ${u.lines} 行`}${esc(staleNote)}"><span class="st">${st}</span><span class="name">${name}</span><span class="badges">${badges}</span></div>`;
}
function renderFileList() {
  const { filter, search, collapsed } = state.list;
  const suites = suitesOf();
  let html = '', any = false;
  for (const [name, us] of suites) {
    const shown = us.filter(u => unitMatchesFilter(u, filter) && unitMatchesSearch(u, search));
    if (!shown.length) continue;            // 当前筛选/搜索下没有行的套件不渲染组头
    any = true;
    const r = us.filter(u => u.reviewed).length;
    const closed = collapsed.has(name);
    const st = us.filter(u => u.reviewed_stale).length;
    html += `<div class="suite-head${closed ? ' closed' : ''}" data-suite="${esc(name)}" title="${esc(name)} · 已审阅 ${r} / ${us.length}${st ? `（${st} 个审阅后有改动）` : ''} · race ${us.reduce((a, u) => a + u.races, 0)} · 待确认 ${us.reduce((a, u) => a + unitTodoCount(u), 0)}${state.list.suite === name ? ' · 已设为「下一个未审阅」的范围' : ''}">${icon('chev', 'sm chev')}<span class="name">${esc(name)}</span><span class="cnt num">${r} / ${us.length}</span><div class="bar"><i style="width:${(r / us.length * 100).toFixed(1)}%"></i></div></div>`;
    if (!closed) html += shown.map(rowHtml).join('');
  }
  if (!any) html = '<div class="fl-empty">没有匹配的文件</div>';
  $('#flist').innerHTML = html;
}
/* 列表滚动到当前行并高亮 */
function scrollListToCurrent() {
  const row = $('#flist .row.active');
  if (row) row.scrollIntoView({ block: 'nearest' });
}
function locateSuite(name) {
  state.list.collapsed = new Set([...suitesOf().keys()].filter(s => s !== name));
  renderFileList();
  const head = $(`.suite-head[data-suite="${CSS.escape(name)}"]`);
  if (head) head.scrollIntoView({ block: 'start' });
}
function renderTopbar() {
  const chip = $('#branchChip');
  chip.classList.toggle('bad', state.branch !== 'share-list-gt');
  chip.innerHTML = `${icon('branch', 'sm')}${esc(state.branch || '?')}`;
  renderProgress();
  renderSuitesBar();
  $('#btnUndo').innerHTML = icon('undo') + '<span class="lbl">撤销</span>';
  $('#btnRedo').innerHTML = icon('redo') + '<span class="lbl">重做</span>';
  $('#btnUndo').disabled = !state.undo.length;
  $('#btnRedo').disabled = !state.redo.length;
  $('#btnPrev').innerHTML = icon('up');
  $('#btnNext').innerHTML = icon('down');
  $('#btnTheme').innerHTML = icon(themeIcon());
  $('#btnTheme').title = `主题：${THEME_TEXT[themeMode()]}（点击切换：浅 / 深 / 跟随系统）`;
  $('#btnSettings').innerHTML = icon('gear');
  renderPills();
  renderMarkButton();
  renderModeCtl();
  const tb = $('#topBanner');
  tb.hidden = state.branch === 'share-list-gt' || !state.branch;
  tb.textContent = '服务端不在 share-list-gt 分支，保存会被拒绝';
  updateSaveButton();
}
function updateSaveButton() {
  const idx = state.index;
  const errs = idx ? idx.clientErrors.length : 0;
  $('#btnSave').disabled = !state.unit || state.save.saving || (!state.save.dirty) || errs > 0 || state.branch !== 'share-list-gt';
}
/* 当前单元的审阅状态，以服务端判定为准（reviewstate.py）：
   - reviewed：算已审阅（文件标记为真且审阅之后没有被改动）；
   - flag：文件里记录的标记（审阅后被改动时仍为真，所以「取消已审阅」仍可用）；
   - stale：审阅之后有改动（reviewed 为假、flag 为真），changedAt 为那次改动的时间；
   - 目录单元按成员判定：members[当前成员]；all = 全部成员都算已审阅。
   旧服务端没有 review_state 时退回文件里的标记。 */
function memberReviewState(member) {
  const rs = state.unit && state.unit.review_state;
  const ms = rs && rs.members ? rs.members[member] : null;
  const flag = !!(state.data && (state.data.reviewed_members || {})[member]);
  return { reviewed: ms ? !!ms.reviewed : flag, flag, stale: ms ? !!ms.stale : false, changedAt: ms ? ms.changed_at || null : null };
}
function reviewedState() {
  if (!state.unit || !state.data) return { reviewed: false, flag: false, stale: false, changedAt: null, all: false, partial: false };
  const rs = state.unit.review_state || null;
  if (state.unit.dir_unit) {
    const cur = memberReviewState(state.member);
    const rm = state.data.reviewed_members || {};
    const anyStale = rs && rs.members ? Object.values(rs.members).some(m => m && m.stale) : false;
    return { ...cur, all: rs ? !!rs.reviewed : !!state.data.reviewed, partial: Object.keys(rm).length > 0, anyStale };
  }
  const flag = !!state.data.reviewed;
  return { reviewed: rs ? !!rs.reviewed : flag, flag, stale: rs ? !!rs.stale : false, changedAt: rs ? rs.changed_at || null : null, uncommitted: rs ? !!rs.uncommitted : false, all: rs ? !!rs.reviewed : flag };
}
function renderMarkButton() {
  const b = $('#btnMark');
  const rs = reviewedState();
  const dir = isDirUnit();
  /* Marking also saves and commits unsaved edits, so say so when there are any. */
  const save = state.save.dirty ? '保存并' : '';
  b.classList.toggle('done', rs.reviewed);
  b.classList.toggle('stale', !rs.reviewed && rs.flag);
  if (rs.reviewed) b.innerHTML = `${icon('check')}已审阅 ▾`;
  else if (rs.flag) b.innerHTML = `${icon('warn')}${dir ? `${save}重新标记当前文件已审阅` : `${save}重新标记已审阅`} ▾`;   // 审阅后有改动：文件标记仍为真
  else b.innerHTML = `${icon('check')}${dir ? `${save}标记当前文件已审阅` : `${save}标记已审阅`}`;
  b.title = rs.reviewed ? '点击：取消已审阅 / 重新标记'
    : rs.flag ? `审阅之后有改动（${rs.changedAt ? fmtIso(rs.changedAt) : '尚未提交'}），不再算已审阅：点击重新标记（${save ? '保存并' : ''}标记已审阅）或取消已审阅 (Ctrl+M)`
    : (dir ? '标记当前文件已审阅并保存 (Ctrl+M)' : '标记已审阅并保存 (Ctrl+M)');
  b.disabled = !state.unit || state.save.saving;
}
function renderModeCtl() {
  $$('#modeCtl button').forEach(b => b.classList.toggle('on', b.dataset.mode === state.view.mode));
}
/* 4.10 状态 pill */
function renderPills() {
  const host = $('#pills');
  let html = '';
  if (state.save.dirty) html += `<span class="pill dirty" title="有未保存的修改">未保存</span>`;
  if (state.save.saving) html += `<span class="pill dirty" title="正在保存"><span class="spin"></span>${state.save.phase === 'check' ? '检查磁盘上的版本…' : '保存中…'}</span>`;
  const job = state.job;
  if (job) {
    const t = fmtTime(job.time);
    if (job.state === 'queued') html += `<span class="pill job queued" title="${esc(job.message || '')}">提交排队中</span>`;
    else if (job.state === 'running') html += `<span class="pill job running" title="${esc(job.message || '')}"><span class="spin"></span>正在提交并推送…</span>`;
    else if (job.state === 'done') {
      const dry = /^dry run/.test(job.message || '');
      html += `<span class="pill job" title="${esc(job.message || '')}">${icon('check', 'sm')}${dry ? '已保存（试运行，未提交）' : '已提交并推送 ✓'} ${t}</span>`;
    } else if (job.state === 'skipped') html += `<span class="pill job skip" title="${esc(job.message || '')}">没有改动，未提交</span>`;
    else if (job.state === 'failed') {
      const committed = /^committed/.test(job.message || '');
      html += `<span class="pill job fail" title="${esc(job.message || '')}">提交失败：${esc(shorten(job.message || '', 80))}<button data-retry="${job.id}" title="${committed ? '重新推送分支' : '重新保存并提交'}">重试</button></span>`;
    }
  } else if (state.lastDoneTime) html += `<span class="pill clean">已提交 ${fmtTime(state.lastDoneTime)}</span>`;
  host.innerHTML = html;
}
function renderStatus() {
  const idx = state.index;
  const al = state.view.activeLine;
  $('#sbPos').textContent = al != null ? `行 ${al}` + (state.view.col ? ` · 列 ${state.view.col}` : '') : '';
  if (!idx) { $('#sbStats').textContent = ''; return; }
  const nUses = resList().reduce((a, r) => a + (r.use ? r.use.length : 0), 0);
  const nFields = idx.level.filter(l => l > 1).length;
  const races = state.unit.races.length, covered = idx.raceStatus.filter(s => s.covered).length;
  const warns = idx.toConfirm.byGroup.warnings;
  $('#sbStats').textContent = `${idx.n} 个资源${nFields ? `（字段 ${nFields}）` : ''} · ${nUses} 处使用点 · race ${covered}/${races} 已覆盖 · 警告 ${warns}${idx.clientErrors.length ? ` · 错误 ${idx.clientErrors.length}` : ''}`;
  const job = state.job;
  $('#sbJob').textContent = job ? `最近提交任务 #${job.id}：${jobMessage(job)}` : '';
}
function jobMessage(job) {
  const map = { queued: '排队中', running: '提交中…', done: '完成', skipped: '已跳过', failed: '失败' };
  return `${map[job.state] || job.state}${job.message ? ' · ' + shorten(job.message, 100) : ''}`;
}
/* ======================================================================
   10. 右栏：代码区头部 / 横幅 / 资源卡片 / race GT / 待确认
   ====================================================================== */
const expandedCards = new Set();       // 展开「+n 更多」的资源
const todoCollapsed = new Set();
let hintsBannerClosed = false;

function renderAll() {
  if (!state.unit || !state.index) return;
  renderTopbar();
  renderCodeHeader();
  renderBanners();
  rerenderWindow();
  applyFocusClasses();
  renderCards();
  renderRaces();
  renderTodo();
  renderTabs();
  renderStatus();
  updateDatalist();
}
function updateDatalist() {
  const keys = new Set(resList().map(r => r.key));
  const h = hintsOf(state.member);
  if (h && h.names) Object.keys(h.names).forEach(k => keys.add(k));
  $('#keys').innerHTML = [...keys].sort().map(k => `<option value="${esc(k)}">`).join('');
}
/* 成员标签的文字：13 个成员里 12 个以 linux-3.14--drivers-- 开头，去掉多数成员共享的最长前缀后显示有区分度的尾部 */
function memberLabel(p) {
  const names = state.unit.members.map(basename);
  const name = basename(p);
  const sorted = names.slice().sort();
  let best = '';
  for (let i = 1; i < sorted.length; i++) {           // 相邻名字的公共前缀是候选，取覆盖 ≥70% 成员的最长者
    let c = sorted[i - 1], d = sorted[i], k = 0;
    while (k < c.length && k < d.length && c[k] === d[k]) k++;
    let cand = c.slice(0, k);
    while (cand.length > best.length) {
      if (names.filter(n => n.startsWith(cand)).length >= names.length * 0.7) { best = cand; break; }
      cand = cand.slice(0, -1);
    }
  }
  const tail = best.length >= 8 && name.length - best.length >= 6 ? name.slice(best.length) : name;
  return shorten(tail, 34);
}
function renderCodeHeader() {
  const idx = state.index;
  const u = currentUnitSummary() || { suite: '', members: [state.member] };
  $('#crumbs').innerHTML = `<span class="suite" data-suite="${esc(u.suite)}" title="在列表中定位套件">${esc(u.suite)}</span> / <b>${esc(basename(state.member))}</b>`;
  const m = $('#members');
  if (isDirUnit()) {
    m.hidden = false;
    m.innerHTML = state.unit.members.map(p => {
      const ms = memberReviewState(p);
      const mark = ms.reviewed ? icon('check', 'sm') : ms.stale ? icon('warn', 'sm stale') : '';
      const note = ms.stale ? ` · 审阅之后有改动${ms.changedAt ? '（' + fmtIso(ms.changedAt) + '）' : ''}，不再算已审阅` : ms.flag ? ' · 已审阅' : '';
      return `<button data-member="${esc(p)}" class="${p === state.member ? 'on' : ''}${ms.stale ? ' stale' : ''}" title="${esc(p)}${esc(note)}">${mark}${esc(memberLabel(p))}</button>`;
    }).join('');
  } else { m.hidden = true; m.innerHTML = ''; }
  $$('#levels button').forEach(b => b.classList.toggle('on', +b.dataset.lv === state.view.levelMax));
  const lg = $('#legend');
  const vis = idx.order.filter(i => visible(i));
  lg.innerHTML = vis.map(i => `<span class="lg res-${idx.color[i]}${state.view.focusKey === idx.key[i] ? ' on' : ''}" data-key="${esc(idx.key[i])}" title="${esc(idx.key[i])} · ${idx.level[i]} 层 · 点击选中"><span class="lt">${idx.letter[i]}</span>${esc(idx.key[i])}</span>`).join('')
    + (idx.n > 12 ? `<span class="note" title="颜色按 12 色循环；请点卡片或图例定位">资源超过 12 个，颜色会重复，请点卡片定位</span>` : '');
  $('#levelEcho').textContent = '显示层级：' + (state.view.levelMax ? `≤ ${state.view.levelMax} 层` : '全部');
  $('#resHead').innerHTML = `资源 ${idx.n} <small>字段 ${idx.level.filter(l => l > 1).length} · 根 ${idx.order.filter(i => idx.rootIdx[i] == null).length}</small>`;
  const big = $('#bigFileNote');
  const src = currentSource();
  const need = src && src.nlines > 3000;
  if (need) { big.hidden = false; big.textContent = `大文件（${src.nlines.toLocaleString()} 行）：只渲染可见部分`; }
  else big.hidden = true;
}
function renderBanners() {
  const host = $('#banners');
  const idx = state.index;
  let html = '';
  if (!state.unit.exists) html += `<div class="banner warn">${icon('warn', 'sm')}这个文件的 share_list.json 还没有生成。你可以直接开始标注，保存时会创建文件。</div>`;
  if (state.unit.hints && state.unit.hints[state.member] == null && !hintsBannerClosed) html += `<div class="banner info">${icon('info', 'sm')}没有预分析提示数据，行级建议按行文本推断。<button class="x" data-close="hints" title="关闭">${icon('x', 'sm')}</button></div>`;
  if (idx && idx.clientErrors.length) html += `<div class="banner err" data-goto="todo">${icon('error', 'sm')}这个文件有 ${idx.clientErrors.length} 个校验错误，修正后才能保存。点击查看。</div>`;
  const rs = reviewedState();
  if (rs.stale) html += `<div class="banner warn" data-mark="stale">${icon('warn', 'sm')}审阅之后有改动${rs.changedAt ? '（' + esc(fmtIso(rs.changedAt)) + '）' : ''}，这个文件不再算已审阅。${isDirUnit() ? '重新标记当前文件' : '重新标记'}或取消已审阅。</div>`;
  host.innerHTML = html;
  requestAnimationFrame(updateWindow);
}
function renderTabs() {
  const idx = state.index;
  const races = state.unit.races.length;
  const todo = idx.toConfirm.pending - idx.clientErrors.length;   // 四个分组的待处理数（错误另算）
  const errs = idx.clientErrors.length;
  $('#cntRes').textContent = idx.n;
  $('#cntRace').textContent = races || '';
  $('#cntRace').classList.toggle('zero', !races);
  $('#cntRace').classList.toggle('warn', races > 0 && idx.raceStatus.some(s => !s.covered));
  $('#cntTodo').textContent = todo + errs;
  $('#cntTodo').className = 'cnt' + (errs ? ' err' : todo ? ' warn' : ' zero');
  $$('#tabs button').forEach(b => b.classList.toggle('on', b.dataset.t === state.view.rightTab));
  $('#p-resources').hidden = state.view.rightTab !== 'resources';
  $('#p-race').hidden = state.view.rightTab !== 'race';
  $('#p-todo').hidden = state.view.rightTab !== 'todo';
}
function resWarnings(idx, resIdx) {
  const key = idx.key[resIdx];
  return idx.toConfirm.warnings.filter(w => !w.confirmed && (w.text.startsWith(key + '：') || w.text.startsWith(key + ': ') || w.text.startsWith(key + '（')));
}
/* decl/impl 的显示：本成员显示行号（可点），其他成员显示短名（可点切换），单元外只显示路径 */
function locLink(idx, resIdx, kind) {
  const loc = idx.declLoc[resIdx][kind];
  const label = kind === 'decl' ? '声明' : '定义';
  if (!loc) return `${label} <span class="na">—</span>`;
  if (loc.path === state.member) return `${label} <a data-ln="${loc.line}">${loc.line}</a>`;
  if (state.unit.members.includes(loc.path)) return `${label} <a data-member-ln="${esc(loc.path)}:${loc.line}" title="${esc(loc.path)}">${esc(shorten(basename(loc.path), 14))}:${loc.line}</a>`;
  return `${label} <span class="ext" title="${esc(loc.path)}（不在本单元内，不可跳转）">${esc(shorten(basename(loc.path), 16))}:${loc.line}</span>`;
}
function useChipHtml(idx, resIdx, loc, extraCls = '') {
  const u = loc.entry;
  return `<span class="usechip res-${idx.color[resIdx]}${u.type === 'indirect' ? ' ind' : ''}${extraCls}" data-use="${esc(loc.path + ':' + loc.line)}" title="${idx.letter[resIdx]} ${esc(idx.key[resIdx])} · 第 ${loc.line} 行 · ${u.op.join(' ')} · ${u.type}"><b>${loc.line}</b> ${u.op.join('')}${loc.path !== state.member ? ' ' + esc(shorten(basename(loc.path), 10)) : ''}</span>`;
}
function renderCards() {
  const idx = state.index;
  const host = $('#cards');
  const fk = state.view.focusKey;
  const dlCount = new Map();
  idx.key.forEach(k => dlCount.set(k, (dlCount.get(k) || 0) + 1));
  let html = '';
  if (!idx.n) html = '<div class="cards empty">还没有资源。划选代码、点击行号或操作标记即可添加。</div>';
  for (const r of idx.order) {
    const root = idx.rootIdx[r];
    if (root != null && state.view.collapsedRoots.has(root)) continue;
    if (!visible(r)) continue;                      // 层级筛选：隐藏更深的字段卡片（§4.5）
    const res = resList()[r];
    const cls = ['card', 'res-' + idx.color[r], root != null ? 'field' : '', 'lv' + idx.level[r],
      fk === idx.key[r] ? 'sel' : '', fk != null && fk !== idx.key[r] ? 'dim' : '',
      resWarnings(idx, r).length || idx.toConfirm.aUses.some(a => a.resIdx === r && !a.confirmed) || idx.toConfirm.notes.some(n => n.key === idx.key[r] && !n.confirmed) ? 'has-warning' : '',
      state.cardEdit && state.cardEdit.resIdx === r ? 'editing' : '', state.cardEdit && state.cardEdit.resIdx === r && state.cardEdit.invalid ? 'invalid' : ''].join(' ');
    const kids = root == null ? (idx.children.get(r) || []) : [];
    const group = [...resourceGroup(r)];           // 删除时会一起移除的资源（本资源 + 其后代字段）
    const groupUses = group.reduce((a, i) => a + (resList()[i].use || []).length, 0);
    const pcStyle = root != null ? ` style="--pc: var(--res-${idx.color[root]})"` : '';   // 字段卡片左侧的父资源色竖线
    let h = `<div class="h">`;
    h += root == null && kids.some(visible) ? `<button class="collapse" data-collapse="${r}" title="折叠/展开字段">${icon('chev', 'sm')}</button>` : root == null ? '<span style="width:18px;flex:none"></span>' : '';
    const sameKey = dlCount.get(idx.key[r]) > 1;
    const declLine = idx.declLoc[r].decl ? idx.declLoc[r].decl.line : null;
    h += `<span class="lt">${idx.letter[r]}</span><span class="key" title="${esc(idx.key[r])}">${esc(idx.key[r])}${sameKey && declLine ? `<span class="dl">（第 ${declLine} 行）</span>` : sameKey ? `<span class="dl">（声明 ${res.decl ? esc(shorten(basename(idx.declLoc[r].decl ? idx.declLoc[r].decl.path : ''), 10)) : 'null'}）</span>` : ''}${root != null ? '<span class="fld">字段</span>' : ''}</span>`;
    for (const t of res.type) h += `<span class="tb${t === 'heap' ? ' heap' : ''}">${t}</span>`;
    h += `<span class="lv">${idx.level[r]} 层</span></div>`;
    const st = idx.opStats[r];
    const usesHere = (res.use || []).map(u => ({ u, loc: parseLoc(u.line) })).filter(x => x.loc && x.loc.path === state.member).sort((a, b) => a.loc.line - b.loc.line);
    const usesOther = (res.use || []).map(u => ({ u, loc: parseLoc(u.line) })).filter(x => x.loc && x.loc.path !== state.member);
    const nUses = usesHere.length + usesOther.length;
    let m = `<div class="m"><span>${locLink(idx, r, 'decl')} · ${locLink(idx, r, 'impl')}</span><span>使用 <b class="num">${nUses}</b> 处</span><span class="mono num">${['R', 'W', 'A'].filter(o => st[o]).map(o => o + st[o]).join(' ') || '—'}</span></div>`;
    let uses = '';
    if (!nUses) uses = '<div class="none">没有使用点</div>';
    else {
      const shown = expandedCards.has(r) ? usesHere : usesHere.slice(0, 8);
      uses = `<div class="uses">${shown.map(x => useChipHtml(idx, r, { ...x.loc, entry: x.u })).join('')}${usesHere.length > 8 && !expandedCards.has(r) ? `<span class="usechip more" data-more-uses="${r}">+${usesHere.length - 8} 更多</span>` : ''}</div>`;
      if (usesOther.length) uses += `<div class="others">其他文件 ${usesOther.length} 处：${usesOther.sort((a, b) => a.loc.path.localeCompare(b.loc.path) || a.loc.line - b.loc.line).map(x => useChipHtml(idx, r, { ...x.loc, entry: x.u })).join('')}</div>`;
    }
    const declTitle = `title="${esc(idx.letter[r] + ' ' + idx.key[r] + ' · ' + (idx.declLoc[r].decl && idx.declLoc[r].impl && idx.declLoc[r].decl.line === idx.declLoc[r].impl.line ? '声明 = 定义' : idx.declLoc[r].decl ? '声明' : '定义') + ' · 第 ' + declLine + ' 行')} "`;
    let body = '';
    if (state.cardEdit && state.cardEdit.resIdx === r) body = cardEditHtml(idx, r, res);
    else if (state.cardDelete === r) {
      const others = group.filter(i => i !== r);
      const descs = others.length ? `同时删除 ${others.map(i => idx.key[i]).join('、')}` : '';
      const inRace = (state.unit.races || []).some(x => group.some(i => labelMatches(idx.key[i], x.key, idx.rootNames)));
      body = `<div class="confirm"><span>删除资源 ${esc(idx.key[r])} 及其 ${groupUses} 处使用点？${descs ? esc(descs) : ''}${inRace ? ' race GT 引用了这些资源。' : ''}</span><button class="btn sm danger" data-delete-ok="${r}">删除</button><button class="btn sm" data-delete-cancel="${r}">取消</button></div>`;
    }
    html += `<div class="${cls}" data-card="${r}"${pcStyle} ${declTitle}>${h}${m}${uses}${body}${state.cardEdit && state.cardEdit.resIdx === r ? '' : `<span class="acts"><button data-edit="${r}">${icon('pencil', 'sm')}编辑</button><button class="del" data-delete="${r}">${icon('trash', 'sm')}删除</button></span>`}</div>`;
  }
  host.innerHTML = html;
}
/* 4.7 race GT 面板 */
function renderRaces() {
  const idx = state.index;
  const host = $('#p-race');
  const races = state.unit.races;
  if (!races.length) {
    host.innerHTML = `<div class="empty"><b>race GT（无）</b>这个文件没有 race 标注。race GT 只覆盖 226 个 racing 程序；其余文件的资源按标注指南核对。</div>`;
    return;
  }
  const covered = idx.raceStatus.filter(s => s.covered).length;
  let html = `<div class="rp-sum num">${races.length} 条 race · 已覆盖 ${covered} · 未覆盖 ${races.length - covered}</div><div class="races">`;
  races.forEach((race, k) => {
    const st = idx.raceStatus[k];
    html += `<div class="race-card"><div class="h"><span class="n">race ${k + 1}</span><span class="v">${esc(race.shared_variable)} <small>→ 资源 ${esc(race.key)}</small></span><span class="cov ${st.covered ? 'ok' : 'no'}">${st.covered ? '✓ 已覆盖' : '✗ 未覆盖'}</span></div>`;
    if (!st.exists) html += `<div class="missing">资源 ${esc(race.key)} 不存在</div>`;
    for (const side of ['A', 'B']) {
      const s = st.sides[side];
      html += `<div class="side"><span class="s">${side} 侧</span>`;
      html += s.lines.map(l => `<span class="ln" data-ln="${l.line}" data-member="${esc(race.file)}" title="跳转到第 ${l.line} 行">第 ${l.line} 行</span><span class="cov ${l.covered ? 'ok' : 'no'}">${l.covered ? '✓' : '✗'}</span>`).join('');
      const how = s.lines.find(l => l.covered && l.how);
      if (how) html += `<span class="how"><span class="lt res-${idx.color[idx.keyToIdx.get(how.how.key)[0]]}">${how.how.letter}</span>${esc(how.how.key)}：${how.how.op.join(', ')}（${how.how.type}）</span>`;
      if (!s.covered) html += `<button class="btn sm" data-race-add="${k}" data-side="${side}">在此行添加使用点</button>`;
      html += `</div>`;
    }
    if (!st.exists) html += `<div class="side"><button class="btn sm" data-race-create="${k}">创建资源并添加使用点</button></div>`;
    const notes = (state.unit.notes || []).filter(n => n.file === race.file && n.key === race.key);
    for (const n of notes) html += `<div class="note">${icon('info', 'sm')} ${esc(n.issue || '')}</div>`;
    html += `<div class="fmt">原始标注行（格式化后）：A ${race.fmt.A.join(', ')} / B ${race.fmt.B.join(', ')} · 文件 ${esc(basename(race.file))}</div></div>`;
  });
  host.innerHTML = html + '</div>';
}
/* 4.8 待确认面板 */
/* 待确认分组（§4.8）：错误置顶，然后四个可确认的分组。只列待处理项，除非打开了「显示已确认」 */
const GROUP_TITLES = { a: 'A 类使用点', notes: '分析备注', warn: '校验警告', flags: '预分析 flags' };
function todoGroups() {
  const idx = state.index;
  const t = idx.toConfirm;
  const showDone = state.view.showConfirmed;
  const pick = items => showDone ? items : items.filter(x => !x.confirmed);
  const groups = [];
  if (idx.clientErrors.length) groups.push({ id: 'errors', title: '错误（必须修复才能保存）', cls: 'err', icon: 'error', items: t.errors.map(e => ({ kind: 'error', text: e.text, server: e.server })) });
  groups.push({ id: 'a', title: GROUP_TITLES.a, cls: '', icon: 'dot', items: pick(t.aUses).map(a => ({ kind: 'a', item: a })) });
  groups.push({ id: 'notes', title: GROUP_TITLES.notes, cls: '', icon: 'info', items: pick(t.notes).map(n => ({ kind: 'note', item: n })) });
  groups.push({ id: 'warn', title: GROUP_TITLES.warn, cls: 'warn', icon: 'warn', items: pick(t.warnings).map(w => ({ kind: 'warning', item: w })) });
  groups.push({ id: 'flags', title: GROUP_TITLES.flags, cls: '', icon: 'flag', items: pick(t.flags).map(f => ({ kind: 'flag', item: f })) });
  return groups;
}
/* 确认 / 撤销确认：改动 confirmed 列表，是一个普通的撤销步骤，不自动保存 */
function confirmIds(ids, label) {
  ids = ids.filter(Boolean);
  if (!ids.length) return;
  const before = snapshot();
  setConfirmed([...confirmedList(), ...ids]);
  pushUndo(label, before);
  rebuild(); renderAll();
}
function unconfirmIds(ids, label) {
  ids = ids.filter(Boolean);
  if (!ids.length) return;
  const before = snapshot();
  const rm = new Set(ids);
  setConfirmed(confirmedList().filter(id => !rm.has(id)));
  pushUndo(label, before);
  rebuild(); renderAll();
}
/* 一项连同它的孪生（客户端/服务端对同一件事的两种文案） */
const idsWithTwins = it => [it.id, ...(it.twins || [])];
/* 按 id 找待确认条目（含被客户端版本代表的服务端警告） */
function findTodoItem(id) {
  const t = state.index.toConfirm;
  return [...t.aUses, ...t.notes, ...t.warnings, ...t.serverWarnings, ...t.flags].find(x => x.id === id) || null;
}
function pendingIdsOf(groupId) {
  const t = state.index.toConfirm;
  const src = groupId === 'a' ? t.aUses : groupId === 'notes' ? t.notes : groupId === 'warn' ? t.warnings : groupId === 'flags' ? t.flags : [...t.aUses, ...t.notes, ...t.warnings, ...t.flags];
  const ids = new Set();
  src.filter(x => !x.confirmed && x.id != null).forEach(x => idsWithTwins(x).forEach(id => ids.add(id)));
  return [...ids];
}
/* 尚未保存的确认：confirmed 与上次保存时不同 */
const unsavedConfirms = () => normConfirmed(state.data.confirmed) !== normConfirmed(state.savedConfirmed);
function renderTodo() {
  const idx = state.index;
  const t = idx.toConfirm;
  const host = $('#p-todo');
  const groups = todoGroups();
  const shown = groups.reduce((a, g) => a + g.items.length, 0);
  const showDone = state.view.showConfirmed;
  const doneCount = [...t.aUses, ...t.notes, ...t.warnings, ...t.flags].filter(x => x.confirmed).length;
  const todoPending = t.pending - idx.clientErrors.length;
  const unsaved = unsavedConfirms();
  let head = `<div class="rp-head todo-head"><span class="t">待确认 <small>待处理 ${todoPending}${doneCount ? ` · 已确认 ${doneCount}` : ''}${idx.clientErrors.length ? ` · 错误 ${idx.clientErrors.length}` : ''}</small></span>`;
  if (t.supported && todoPending) head += `<button class="btn sm primary" data-confirm-all="all" title="把所有待处理条目标记为已确认（需要保存才会写入文件）">全部确认</button>`;
  if (unsaved) head += `<button class="btn sm" data-todo-save="1" title="保存（含已确认的条目）并提交 (Ctrl+S)">保存</button><button class="btn sm ok" data-todo-mark="1" title="保存并标记已审阅：服务端会把剩余待确认条目一并记为已确认 (Ctrl+M)">保存并标记已审阅</button>`;
  if (t.supported && doneCount) head += `<button class="btn sm${showDone ? ' on' : ''}" data-toggle-confirmed="1" title="${showDone ? '隐藏已确认的条目' : '显示已确认的条目（可撤销确认）'}">${icon(showDone ? 'check' : 'circle', 'sm')}显示已确认</button>`;
  head += '</div>';
  if (!shown) {
    host.innerHTML = head + (doneCount && !showDone ? '<div class="empty">没有待处理的条目。<br>已确认的条目可用「显示已确认」查看或撤销。</div>' : '<div class="empty">没有待确认条目。</div>');
    return;
  }
  let html = head + '<div class="todo">';
  for (const g of groups) {
    if (!g.items.length) continue;
    const closed = todoCollapsed.has(g.id);
    const pending = g.id === 'errors' ? g.items.length : t.byGroup[g.id];
    const done = g.id === 'errors' ? 0 : (g.id === 'a' ? t.aUses : g.id === 'notes' ? t.notes : g.id === 'warn' ? t.warnings : t.flags).filter(x => x.confirmed).length;
    html += `<div class="grp${closed ? ' closed' : ''}"><div class="gh" data-group="${g.id}">${icon('chev', 'sm chev')}${esc(g.title)} <span class="cnt${g.cls ? ' ' + g.cls : ''}${pending ? '' : ' zero'}">${pending}</span>${done ? `<span class="cnt done">${done} 已确认</span>` : ''}${g.id !== 'errors' && pending && t.supported ? `<button class="gh-act" data-confirm-all="${g.id}" title="确认本组全部待处理条目">全部确认</button>` : ''}</div><div class="items">`;
    if (!g.items.length) html += '<div class="empty">无</div>';
    for (const it of g.items) html += todoItemHtml(idx, it, t);
    html += '</div></div>';
  }
  host.innerHTML = html + '</div>';
}
function todoItemHtml(idx, it, t) {
  if (it.kind === 'error') return `<div class="item e">${icon('error', 'sm')}<span class="txt">${esc(it.text)}${it.server ? '<span class="tag">服务端</span>' : ''}</span></div>`;
  const item = it.item;
  const conf = item.confirmed;
  const act = item.id != null && t.supported
    ? (conf ? `<button class="item-act" data-unconfirm="${esc(item.id)}" title="撤销确认（重新变为待处理）">撤销确认</button>` : `<button class="item-act" data-confirm="${esc(item.id)}" title="标记为已确认（需要保存）">确认</button>`)
    : '';
  const cls = `item${conf ? ' confirmed' : ''}`;
  if (it.kind === 'a') {
    const a = item, loc = a.loc;
    const stale = !resList()[a.resIdx] || !resList()[a.resIdx].use.some(u => u.line === locOf(loc.path, loc.line));
    return `<div class="${cls} a${stale ? ' stale' : ''}" data-use-edit="${esc(locOf(loc.path, loc.line))}" data-res="${a.resIdx}">${icon('dot', 'sm')}<span class="txt"><b>A</b> ${esc(idx.key[a.resIdx] ?? '?')} 第 <span class="ln">${loc.line}</span> 行 · ${a.type} · 资源 ${idx.letter[a.resIdx] ?? '?'}${stale ? '<span class="tag">已失效</span>' : ''}${isDirUnit() && loc.path !== state.member ? ` <span class="tag">${esc(shorten(basename(loc.path), 18))}</span>` : ''}</span>${act}</div>`;
  }
  if (it.kind === 'note') {
    const n = item;
    const stale = n.line != null && !(idx.keyToIdx.get(n.key) || []).some(ri => resList()[ri].use.some(u => { const l = parseLoc(u.line); return l && l.path === n.file && l.line === n.line; }));
    return `<div class="${cls}${stale ? ' stale' : ' static'}" data-note="${esc((n.file || '') + ':' + (n.key || '') + ':' + (n.line ?? ''))}">${icon('info', 'sm')}<span class="txt"><b>${esc(n.key || '')}</b>${n.line != null ? ` 第 <span class="ln">${n.line}</span> 行` : ''}：${esc(n.issue || '')}${stale ? '<span class="tag">已失效</span>' : ''}${isDirUnit() && n.file && n.file !== state.member ? ` <span class="tag">${esc(shorten(basename(n.file), 18))}</span>` : ''}</span>${act}</div>`;
  }
  if (it.kind === 'warning') {
    /* 服务端英文格式 / 客户端中文格式 / race 未覆盖：能解析出行号的加跳转 */
    const text = item.text;
    let m, ref = null, key = null;
    if ((m = text.match(/^(\S+?): line (\S+?):(\d+)\s+is\s+marked/))) { ref = ((state.unit.members.find(p => basename(p) === m[2])) || state.member) + ':' + m[3]; key = m[1]; }
    else if ((m = text.match(/^(\S+?)：第 (\d+) 行标为/))) { ref = state.member + ':' + m[2]; key = m[1]; }
    else if ((m = text.match(/^race GT 未覆盖：(.+?)（([AB]) 侧）第 (\d+) 行/))) { const race = state.unit.races.find(r => r.shared_variable === m[1] && r.file === state.member); ref = state.member + ':' + m[3]; key = race ? race.key : null; }
    else if ((m = text.match(/^race GT not covered: (.+) \(([AB])\) at any of (\S+):\[(\d+)/))) { const race = state.unit.races.find(r => r.shared_variable === m[1] && basename(r.file) === m[3]); ref = (race ? race.file : state.member) + ':' + m[4]; key = race ? race.key : null; }
    else if ((m = text.match(/^(\S+): (?:global|static) variable declared at (\S+?):(\d+) has no resource$/))) { ref = ((state.unit.members.find(p => basename(p) === m[2])) || state.member) + ':' + m[3]; key = m[1]; }
    const tags = item.client ? '' : '<span class="tag">服务端</span>';
    return `<div class="${cls} w${ref ? '' : ' static'}" ${ref ? `data-warn-ln="${esc(ref)}" data-warn-key="${esc(key || '')}"` : ''} title="${esc(text)}">${icon('warn', 'sm')}<span class="txt">${esc(translateWarning(text))}${tags}</span>${act}</div>`;
  }
  const f = item;
  return `<div class="${cls}" data-flag-ln="${esc(f.file || state.member)}:${f.line}" title="${esc(f.detail || '')}">${icon('flag', 'sm')}<span class="txt">${esc(FLAG_TEXT[f.kind] || f.kind)} · 第 <span class="ln">${f.line}</span> 行${isDirUnit() && f.file && f.file !== state.member ? ` · ${esc(shorten(basename(f.file), 18))}` : ''}${f.detail ? ' · ' + esc(shorten(f.detail.replace(/\s+/g, ' '), 90)) : ''}</span>${act}</div>`;
}
/* 服务端英文警告 → 中文（与服务端文案结构对应） */
function translateWarning(w) {
  let m;
  if ((m = w.match(/^(\S+): line (\S+?):(\d+) is marked direct but does not spell the key$/))) return `<b>${esc(m[1])}</b>：第 <span class="ln">${m[3]}</span> 行标为 direct，但该行没有写出 key${m[2] !== basename(state.member) ? `（${esc(m[2])}）` : ''}`;
  if ((m = w.match(/^(\S+): line (\S+?):(\d+) is marked indirect but spells the key$/))) return `<b>${esc(m[1])}</b>：第 <span class="ln">${m[3]}</span> 行标为 indirect，但该行写出了 key${m[2] !== basename(state.member) ? `（${esc(m[2])}）` : ''}`;
  if ((m = w.match(/^(\S+): (global|static) variable declared at (\S+?):(\d+) has no resource$/))) return `<b>${esc(m[1])}</b>：${m[2] === 'global' ? '文件作用域' : 'static'} 变量（第 <span class="ln">${m[4]}</span> 行，${esc(m[3])}）没有资源`;
  return esc(w);
}
/* ======================================================================
   11. 行级提示弹层（§4.6）
   ====================================================================== */
const popupEl = $('#popup');
const OP_TITLE = 'R：读取；W：写入（赋值左值、++/--、复合赋值为 R+W）；A：取地址或地址逃逸（如 pthread_create(…, &x)）';
const TYPE_TITLE = 'global：文件作用域外部链接；static：static 变量；escape_local：被其他线程访问的局部变量；heap：同时表示该指针到达的堆块';
const ACCESS_TITLE = 'direct：该行写出了资源的名字或路径；indirect：经别名、指针参数或宏访问';

/* decl/impl 输入框：17 / path:17 / null / 留空 */
function parseLocInput(text) {
  text = String(text ?? '').trim();
  if (!text || text.toLowerCase() === 'null') return null;
  let m;
  if (/^\d+$/.test(text)) return { path: state.member, line: parseInt(text, 10), text: locOf(state.member, parseInt(text, 10)) };
  if ((m = text.match(/^(.+):(\d+)$/))) return { path: m[1], line: parseInt(m[2], 10), text: locOf(m[1], parseInt(m[2], 10)) };
  return undefined;  // 格式错误
}
function validateDraft(d) {
  const errs = [];
  const fe = { key: [], type: [], decl: [], impl: [], parent: false };
  const key = d.key.trim();
  if (!key) fe.key.push('key 不能为空');
  else if (!KEY_RE.test(key)) fe.key.push('key 必须形如 name 或 name.field（-> 写成 .）');
  else if (key.includes('.')) {
    const parent = key.slice(0, key.lastIndexOf('.'));
    if (!state.index.keyToIdx.has(parent)) { fe.key.push(`需要父资源 ${parent}`); fe.parent = true; }
  }
  const storage = [...d.types].filter(t => STORAGE_TYPES.includes(t));
  if (storage.length !== 1) fe.type.push('type 必须恰好选择 global / static / escape_local 之一');
  const decl = parseLocInput(d.decl), impl = parseLocInput(d.impl);
  /* 行范围：已加载源码的成员用源码行数，其余成员用 /api/unit 给的 nlines */
  const linesOf = p => (state.source.get(p) || {}).nlines || (state.unit && state.unit.nlines && state.unit.nlines[p]) || null;
  if (decl === undefined) fe.decl.push('格式应为 17、path:17、null 或留空');
  else if (decl && decl.line < 1) fe.decl.push('行号必须 ≥ 1');
  else if (decl && linesOf(decl.path) != null && decl.line > linesOf(decl.path)) fe.decl.push(`行 ${decl.line} 超出范围（共 ${linesOf(decl.path)} 行）`);
  if (impl === undefined) fe.impl.push('格式应为 17、path:17、null 或留空');
  else if (impl) {
    if (!state.unit.members.includes(impl.path)) fe.impl.push(`${basename(impl.path)} 不是本单元的成员`);
    else if (linesOf(impl.path) != null && impl.line > linesOf(impl.path)) fe.impl.push(`行 ${impl.line} 超出范围（共 ${linesOf(impl.path)} 行）`);
  }
  if (d.ops && !d.ops.size) errs.push('op 至少选择一项');
  for (const k of ['key', 'type', 'decl', 'impl']) errs.push(...fe[k]);
  return { errs, fe, decl, impl };
}
/* 按 (key, decl) 精确定位，否则按 key 取 decl 行号最小者 */
function locateResource(key, declLoc) {
  const idx = state.index;
  const declStr = declLoc ? declLoc.text : '';
  if (idx.byKeyLine.has(key + '|' + declStr)) return idx.byKeyLine.get(key + '|' + declStr);
  const cands = idx.keyToIdx.get(key);
  if (!cands || !cands.length) return null;
  return cands.slice().sort((a, b) => idx.declLine[a] - idx.declLine[b])[0];
}
function ensureResource(key, types, declLoc, implLoc) {
  const list = resList();
  let r = locateResource(key, declLoc);
  if (r != null) return r;
  if (key.includes('.')) {
    const parent = key.slice(0, key.lastIndexOf('.'));
    if (!state.index.keyToIdx.has(parent)) { list.push(newResource(parent, types, declLoc ? declLoc.text : null, implLoc ? implLoc.text : null)); }
  }
  list.push(newResource(key, types, declLoc ? declLoc.text : null, implLoc ? implLoc.text : null));
  return list.length - 1;
}
/* 候选列表（§4.6 顺序 1–5） */
function buildCandidates(member, line, selText) {
  const idx = state.index;
  const h = hintsOf(member);
  const plain = plainLine(line);
  const cands = [], seen = new Set();
  const add = c => { const k = c.key + '|' + (c.resIdx ?? ''); if (c.key && seen.has(k)) return; if (c.key) seen.add(k); cands.push(c); };
  for (const u of idx.usesByLine.get(line) || []) {
    const names = h && h.names ? (h.names[idx.key[u.resIdx]] || []) : [];
    const sync = names.length && names[0].sync;
    add({ kind: 'use', key: idx.key[u.resIdx], resIdx: u.resIdx, use: u, letter: idx.letter[u.resIdx], color: idx.color[u.resIdx],
      desc: `已有使用点 · ${u.op.join(' ')} · ${u.type} · ${idx.level[u.resIdx]} 层`, sync,
      why: u.type === 'indirect' && !patternFor(idx.key[u.resIdx]).test(plain) ? '该行没有写出资源名，经别名或指针访问' : '' });
  }
  if (h && h.access && h.access[line]) {
    for (const [key, acc] of Object.entries(h.access[line])) {
      if ((idx.keyToIdx.get(key) || []).some(ri => seen.has(key + '|' + ri)) || seen.has(key + '|')) continue;
      const ris = idx.keyToIdx.get(key);
      const letter = ris ? idx.letter[ris[0]] : null, color = ris ? idx.color[ris[0]] : null;
      add({ kind: 'access', key, access: acc, letter, color, desc: `预分析 · ${acc.op.join(' ')} · ${acc.direct ? 'direct' : 'indirect'}`, why: 'symtool 静态分析识别到的访问' });
    }
  }
  for (const { name } of lineIdents(member, line)) {
    if (seen.has(name + '|' + (idx.keyToIdx.get(name) || [''])[0]) || seen.has(name + '|')) continue;
    const ris = idx.keyToIdx.get(name);
    if (ris && ris.length) { add({ kind: 'ident', key: name, resIdx: ris[0], letter: idx.letter[ris[0]], color: idx.color[ris[0]], desc: '匹配资源 · 尚无使用点', why: `${name} 是资源 ${idx.letter[ris[0]]}` }); continue; }
    const names = h && h.names ? h.names[name] : null;
    const e = names ? names.find(x => x.kind !== 'param') : null;
    if (names && !e) continue;                       // 函数参数默认不作为候选
    if (e) {
      const kindText = { global: '变量声明：global', static: '变量声明：static', local: '局部变量', param: '函数参数' }[e.kind] || e.kind;
      add({ kind: 'ident', key: name, hint: e, desc: `${kindText}，第 ${e.line} 行`, sync: e.sync, why: e.kind === 'local' ? '局部变量，请确认是否逃逸（被其他线程访问）' : '' });
      continue;
    }
  }
  /* 行内写出的字段路径（如 d->x 对应 d.x） */
  const stripped = stripCode(plain);
  for (const r of idx.order) {
    if (!idx.key[r].includes('.') || !visible(r) || seen.has(idx.key[r] + '|' + r) || seen.has(idx.key[r] + '|')) continue;
    if (patternFor(idx.key[r]).test(stripped)) add({ kind: 'ident', key: idx.key[r], resIdx: r, letter: idx.letter[r], color: idx.color[r], desc: '匹配资源（行内写出了路径）· 尚无使用点', why: `该行写出了 ${idx.key[r]}` });
  }
  if (selText) {
    const m = selText.match(/[A-Za-z_]\w*/);
    if (m && !seen.has(m[0] + '|')) add({ kind: 'new', key: m[0], desc: '新建资源', why: `以划选的标识符 ${m[0]} 新建资源` });
  }
  if (!cands.length) cands.push({ kind: 'empty', key: '', desc: '新建使用点', why: '' });
  return cands;
}
async function openPopup({ line, lineTo, selText = '', focusKey = null, useRes = null, member = null, key = null, why = '' }) {
  member = member || state.member;
  const lineFrom = Math.max(1, line | 0), lineTo2 = Math.max(lineFrom, (lineTo ?? line) | 0);
  if (member !== state.member) await switchMember(member);
  const candidates = buildCandidates(state.member, lineFrom, selText);
  let selected = 0;
  if (useRes != null) { const i = candidates.findIndex(c => c.kind === 'use' && c.resIdx === useRes); if (i >= 0) selected = i; }
  else if (focusKey) { const i = candidates.findIndex(c => c.key === focusKey); if (i >= 0) selected = i; }
  else if (key) {
    let i = candidates.findIndex(c => c.key === key);
    if (i < 0) { candidates.unshift({ kind: 'new', key, desc: state.index.keyToIdx.has(key) ? '匹配资源 · 新建使用点' : '新建资源', why: why || 'race GT 指定的 key' }); i = 0; }
    selected = i;
  }
  state.popup = { member: state.member, lineFrom, lineTo: lineTo2, selText, candidates, selected, draft: null, editOf: null };
  loadCandidate(selected);
  setActiveLine(lineFrom);
  jumpToLine(lineTo2);
  renderPopup();
  const first = candidates[selected];
  if (first && (first.kind === 'empty' || first.kind === 'new' || !first.letter)) {
    const inp = $('input[name=key]', popupEl);
    if (inp && first.kind === 'empty') { inp.focus(); }
  }
}
/* 把候选的预填值载入表单 */
function loadCandidate(i, opts = {}) {
  const p = state.popup;
  const c = p.candidates[i];
  p.selected = i;
  const idx = state.index;
  let d;
  p.editOf = null;
  if (c.kind === 'use') {
    d = prefillFor(idx, p.member, p.lineFrom, c.key, 'use', c.use);
    p.editOf = { resIdx: c.resIdx, loc: locOf(p.member, p.lineFrom) };
  } else if (c.kind === 'access') d = prefillFor(idx, p.member, p.lineFrom, c.key, 'access', null, c.access);
  else if (c.kind === 'empty') d = { key: '', types: new Set(['escape_local']), decl: '', impl: '', ops: new Set(['R']), access: 'direct', reason: '新建使用点：请填写 key' };
  else d = prefillFor(idx, p.member, p.lineFrom, c.key, 'ident', null, null);
  if (opts.op) d.ops = new Set(opts.op);
  if (opts.key) d.key = opts.key;
  p.draft = d;
  /* 表单的 type/decl/impl 是从哪个资源载入的，以及载入时的值：接受时只有"载入后改过的字段"才写回该资源 */
  const byKey = idx.keyToIdx.get(d.key.trim()) || [];
  p.loadedResIdx = c.resIdx != null ? c.resIdx : (c.kind === 'use' || c.kind === 'access' || c.kind === 'ident') && byKey.length ? byKey[0] : null;
  p.loaded = { types: normalizeTypes([...d.types]), decl: parseLocInput(d.decl) ? parseLocInput(d.decl).text : null, impl: parseLocInput(d.impl) ? parseLocInput(d.impl).text : null };
}
function renderPopup() {
  const p = state.popup;
  if (!p) { popupEl.hidden = true; popupEl.innerHTML = ''; return; }
  const idx = state.index;
  const d = p.draft;
  const v = validateDraft(d);
  const editing = !!p.editOf;
  const lines = p.lineFrom === p.lineTo ? `第 ${p.lineFrom} 行` : `第 ${p.lineFrom}–${p.lineTo} 行`;
  let cands = '';
  p.candidates.forEach((c, i) => {
    const lt = c.letter ? `<span class="lt res-${c.color}">${c.letter}</span>` : `<span class="lt new">${c.kind === 'use' ? '' : '+'}</span>`;
    const acts = c.kind === 'use' ? `<span class="acts"><button data-cand-edit="${i}">编辑</button><button class="del" data-cand-remove="${i}">移除</button></span>` : '';
    cands += `<div class="cand${i === p.selected ? ' sel' : ''}${c.color ? ' res-' + c.color : ''}" data-cand="${i}"><span class="radio"></span>${lt}<span class="desc"><b>${esc(c.key || '（空）')}</b> <span class="muted">· ${esc(c.desc)}</span>${c.sync ? '<span class="sync">同步对象</span>' : ''}${c.why ? `<span class="why">${esc(c.why)}</span>` : ''}</span>${acts}</div>`;
  });
  const chk = (name, on) => `<label class="check${name.length === 1 ? ' op' : ''}" title="${name.length === 1 ? OP_TITLE : TYPE_TITLE}"><input type="checkbox" data-f="${name}" ${on ? 'checked' : ''}>${name}</label>`;
  const src = plainLine(p.lineFrom).trim();
  popupEl.innerHTML = `
    <div class="pp-head"><span class="title">${lines}</span><span class="src" title="${esc(src)}">${esc(shorten(src, 80))}</span><button class="x" data-close="1" title="关闭 (Esc)">${icon('x', 'sm')}</button></div>
    <div class="body">
      <div class="pp-sec">候选（点击选中，表单可改）</div>
      ${cands}
      <form class="form" autocomplete="off">
        <div class="f${v.fe.key.length ? ' err' : ''}"><label>key</label><div class="ctl"><input type="text" name="key" value="${esc(d.key)}" list="keys" spellcheck="false"></div><div class="ferr" data-ferr="key">${v.fe.key.map(esc).join('；')}${v.fe.parent ? `<button type="button" data-create-parent="1">同时创建父资源 ${esc(d.key.trim().slice(0, d.key.trim().lastIndexOf('.')))}</button>` : ''}</div></div>
        <div class="f"><label title="level 等于 key 的层数（a=1，a.b=2），由 key 自动决定">层级（由 key 决定）</label><div class="lv" data-lv>${d.key.trim() ? keyLevel(d.key.trim()) : '—'}</div></div>
        <div class="f wide${v.fe.type.length ? ' err' : ''}"><label>type</label><div class="ctl">${['global', 'static', 'escape_local', 'heap'].map(t => chk(t, d.types.has(t))).join('')}</div><div class="ferr" data-ferr="type">${v.fe.type.map(esc).join('；')}</div></div>
        <div class="f${v.fe.decl.length ? ' err' : ''}"><label>声明行 decl</label><div class="ctl"><input type="text" name="decl" value="${esc(d.decl)}" spellcheck="false" placeholder="17 / path:17 / null"></div><div class="ferr" data-ferr="decl">${v.fe.decl.map(esc).join('；')}</div></div>
        <div class="f${v.fe.impl.length ? ' err' : ''}"><label>定义行 impl</label><div class="ctl"><input type="text" name="impl" value="${esc(d.impl)}" spellcheck="false" placeholder="17 / path:17 / null"></div><div class="ferr" data-ferr="impl">${v.fe.impl.map(esc).join('；')}</div></div>
        <div class="f"><label title="${OP_TITLE}">op</label><div class="ctl">${['R', 'W', 'A'].map(o => `<label class="check op" title="${OP_TITLE}"><input type="checkbox" data-op="${o}" ${d.ops.has(o) ? 'checked' : ''}>${o}</label>`).join('')}</div><div class="ferr" data-ferr="op">${d.ops.size ? '' : 'op 至少选择一项'}</div></div>
        <div class="f"><label title="${ACCESS_TITLE}">访问方式</label><div class="ctl">${['direct', 'indirect'].map(a => `<label class="radio" title="${ACCESS_TITLE}"><input type="radio" name="access" value="${a}" ${d.access === a ? 'checked' : ''}>${a}</label>`).join('')}</div></div>
        <div class="reason"><b>依据：</b>${esc(d.reason)}</div>
      </form>
    </div>
    <div class="pp-foot"><span class="hint">Enter ${editing ? '保存' : '接受'} · 所有字段可改 · 保存后立即更新高亮</span><button class="btn sm" data-close="1">取消 <kbd>Esc</kbd></button><button class="btn sm primary" data-accept="1" ${v.errs.length ? 'disabled' : ''}>${editing ? '保存' : '接受'} <kbd>Enter</kbd></button></div>`;
  popupEl.hidden = false;
  positionPopup();
}
/* 弹层定位：行下方 4px，左缘对齐操作标记列右端（134px）；下方放不下且上方更大时放上方 */
function positionPopup() {
  const p = state.popup;
  if (!p) return;
  const pane = $('.code-pane').getBoundingClientRect();
  const r = lineRect(p.lineTo);
  const top = codeScroll.offsetTop;
  popupEl.style.maxHeight = 'min(70vh, 640px)';       // 先按自然高度测量
  const h = popupEl.offsetHeight || 320;
  const belowSpace = pane.height - r.bottom - 8, aboveSpace = r.top - top - 8;
  const above = belowSpace < h && aboveSpace > belowSpace;
  const avail = Math.max(240, above ? aboveSpace : belowSpace);
  popupEl.style.maxHeight = Math.min(640, avail) + 'px';
  popupEl.style.top = Math.max(top, above ? r.top - Math.min(h, avail) - 4 : r.bottom + 4) + 'px';
  popupEl.style.left = Math.max(8, Math.min(134, pane.width - 440 - 8)) + 'px';
}
function closePopup() {
  if (!state.popup) return;
  state.popup = null;
  popupEl.hidden = true;
  popupEl.innerHTML = '';
  renderAll();
}
/* 弹层内表单事件：改动写回 draft，局部更新 */
popupEl.addEventListener('input', e => {
  const p = state.popup;
  if (!p) return;
  const t = e.target;
  const d = p.draft;
  if (t.name === 'key') d.key = t.value;
  else if (t.name === 'decl') d.decl = t.value;
  else if (t.name === 'impl') d.impl = t.value;
  else if (t.dataset.f) { t.checked ? d.types.add(t.dataset.f) : d.types.delete(t.dataset.f); }
  else if (t.dataset.op) { t.checked ? d.ops.add(t.dataset.op) : d.ops.delete(t.dataset.op); }
  else if (t.name === 'access') d.access = t.value;
  refreshPopupForm();
});
popupEl.addEventListener('change', e => {
  if (e.target.type === 'checkbox') popupEl.dispatchEvent(new Event('input', { bubbles: true }));
});
function refreshPopupForm() {
  const p = state.popup;
  const v = validateDraft(p.draft);
  $('[data-lv]', popupEl).textContent = p.draft.key.trim() && KEY_RE.test(p.draft.key.trim()) ? keyLevel(p.draft.key.trim()) : '—';
  for (const k of ['key', 'type', 'decl', 'impl', 'op']) {
    const host = $(`[data-ferr="${k}"]`, popupEl);
    if (!host) continue;
    const msg = k === 'op' ? (p.draft.ops.size ? '' : 'op 至少选择一项') : v.fe[k].map(esc).join('；');
    const btn = $('[data-create-parent]', host);
    const btnHtml = v.fe.parent && k === 'key' ? `<button type="button" data-create-parent="1">同时创建父资源 ${esc(p.draft.key.trim().slice(0, p.draft.key.trim().lastIndexOf('.')))}</button>` : '';
    if (host.firstChild) { host.innerHTML = msg + btnHtml; } else host.innerHTML = msg + btnHtml;
    host.parentElement.classList.toggle('err', k !== 'op' && v.fe[k].length > 0);
  }
  const acc = $('[data-accept]', popupEl);
  if (acc) acc.disabled = v.errs.length > 0;
}
popupEl.addEventListener('click', e => {
  const p = state.popup;
  if (!p) return;
  const close = e.target.closest('[data-close]');
  if (close) { closePopup(); return; }
  const cp = e.target.closest('[data-create-parent]');
  if (cp) { const key = p.draft.key.trim(); const parent = key.slice(0, key.lastIndexOf('.')); const v = validateDraft(p.draft); const before = snapshot(); ensureResource(parent, p.draft.types, v.decl, v.impl); pushUndo(`创建父资源 ${parent}`, before); rebuild(); renderAll(); renderPopup(); return; }
  const rm = e.target.closest('[data-cand-remove]');
  if (rm) { removeUseAt(p.candidates[+rm.dataset.candRemove]); return; }
  const ed = e.target.closest('[data-cand-edit]');
  if (ed) { loadCandidate(+ed.dataset.candEdit); renderPopup(); return; }
  const cand = e.target.closest('[data-cand]');
  if (cand) { loadCandidate(+cand.dataset.cand); renderPopup(); return; }
  if (e.target.closest('[data-accept]')) { acceptPopup(); }
});
/* 「移除」候选行的使用点（一个撤销步骤） */
function removeUseAt(c) {
  if (!c || c.kind !== 'use') return;
  const before = snapshot();
  const res = resList()[c.resIdx];
  removeUse(res, locOf(state.popup.member, state.popup.lineFrom));
  pushUndo(`移除使用点 ${c.key}@${state.popup.lineFrom}`, before);
  const p = state.popup;
  p.candidates = buildCandidates(p.member, p.lineFrom, p.selText);
  p.selected = 0;
  if (p.candidates.length) loadCandidate(0); else { p.candidates = [{ kind: 'empty', key: '', desc: '新建使用点', why: '' }]; loadCandidate(0); }
  rebuild(); renderAll(); renderPopup();
}
/* 「接受 / 保存」 */
function acceptPopup() {
  const p = state.popup;
  if (!p) return;
  const v = validateDraft(p.draft);
  if (v.errs.length) { refreshPopupForm(); return; }
  const before = snapshot();
  const key = p.draft.key.trim();
  const list = resList();
  const declText = v.decl ? v.decl.text : null, implText = v.impl ? v.impl.text : null;
  const types = normalizeTypes([...p.draft.types]);
  if (p.editOf && list[p.editOf.resIdx]) removeUse(list[p.editOf.resIdx], p.editOf.loc);   // 编辑已有使用点：先移除旧记录
  let resIdx = locateResource(key, v.decl);
  if (resIdx == null) {
    /* 新建资源（字段资源缺父时连同父资源一起创建）：type / decl / impl 全部取自表单 */
    resIdx = ensureResource(key, types, v.decl, v.impl);
    Object.assign(list[resIdx], { type: types, decl: declText, impl: implText });
  } else if (p.loadedResIdx != null && p.loadedResIdx === resIdx && list[resIdx]) {
    /* 表单是从这个资源载入的：只写回用户改动过的 type / decl / impl */
    const res = list[resIdx], ld = p.loaded;
    if (JSON.stringify(types) !== JSON.stringify(ld.types)) res.type = types;
    if (declText !== ld.decl) res.decl = declText;
    if (implText !== ld.impl) res.impl = implText;
  }
  /* 否则：定位到已有资源（key 相同）时只添加使用点，绝不覆盖它的 type / decl / impl */
  const ops = normalizeOps([...p.draft.ops]);
  for (let n = p.lineFrom; n <= p.lineTo; n++) addUse(list[resIdx], locOf(p.member, n), ops, p.draft.access);
  pushUndo(`${p.editOf ? '修改' : '添加'}使用点 ${key}@${p.lineFrom}${p.lineTo > p.lineFrom ? '–' + p.lineTo : ''}`, before);
  state.popup = null;
  popupEl.hidden = true;
  rebuild(); renderAll();
}

/* ======================================================================
   12. 卡片编辑 / 删除（§4.5）
   ====================================================================== */
function startCardEdit(resIdx) {
  const res = resList()[resIdx];
  state.cardDelete = null;
  state.cardEdit = { resIdx, draft: { key: res.key, types: new Set(res.type), decl: locText(res.decl), impl: locText(res.impl) }, invalid: false };
  renderCards();
  const inp = $(`[data-card="${resIdx}"] input[name=key]`);
  if (inp) { inp.focus(); inp.select(); }
}
function cancelCardEdit() { state.cardEdit = null; renderCards(); }
function cardEditHtml(idx, r, res) {
  const d = state.cardEdit.draft;
  const v = validateDraft(d);
  const kids = (idx.children.get(r) || []).length;
  const keyChanged = d.key.trim() !== res.key;
  const renameNote = keyChanged && kids ? `<div class="rename-note">同时把 ${kids} 个字段资源的 key 改为 ${esc(d.key.trim())}.x</div>` : '';
  const dup = !v.fe.key.length && resList().some((x, i) => i !== r && x.key === d.key.trim() && (x.decl ?? '') === (v.decl ? v.decl.text : ''));
  state.cardEdit.invalid = v.errs.length > 0 || dup;
  const dupMsg = dup ? `<div class="ferr">资源 ${esc(d.key.trim())}（声明 ${esc(v.decl ? v.decl.line : 'null')}）已存在</div>` : '';
  const chk = t => `<label class="check" title="${TYPE_TITLE}"><input type="checkbox" data-ef="${t}" ${d.types.has(t) ? 'checked' : ''}>${t}</label>`;
  return `<form class="eform" autocomplete="off">
    <div class="f wide${v.fe.key.length ? ' err' : ''}"><label>key</label><input type="text" name="key" value="${esc(d.key)}" spellcheck="false" data-ekey="1">${renameNote}${v.fe.key.length ? `<div class="ferr">${v.fe.key.map(esc).join('；')}${v.fe.parent ? `<button type="button" data-ecreate-parent="1">同时创建父资源</button>` : ''}</div>` : ''}${dupMsg}</div>
    <div class="f wide${v.fe.type.length ? ' err' : ''}"><label>type</label><div>${['global', 'static', 'escape_local', 'heap'].map(chk).join('')}</div>${v.fe.type.length ? `<div class="ferr">${v.fe.type.map(esc).join('；')}</div>` : ''}</div>
    <div class="f${v.fe.decl.length ? ' err' : ''}"><label>声明行 decl</label><input type="text" name="decl" value="${esc(d.decl)}" spellcheck="false" placeholder="17 / path:17 / null">${v.fe.decl.length ? `<div class="ferr">${v.fe.decl.map(esc).join('；')}</div>` : ''}</div>
    <div class="f${v.fe.impl.length ? ' err' : ''}"><label>定义行 impl</label><input type="text" name="impl" value="${esc(d.impl)}" spellcheck="false" placeholder="17 / path:17 / null">${v.fe.impl.length ? `<div class="ferr">${v.fe.impl.map(esc).join('；')}</div>` : ''}</div>
    <div class="eacts"><span class="hint">Enter 保存 · Esc 取消</span><button type="button" class="btn sm" data-ecancel="1">取消</button><button type="button" class="btn sm primary" data-esave="1" ${v.errs.length || dup ? 'disabled' : ''}>保存</button></div>
  </form>`;
}
$('#cards').addEventListener('input', e => {
  const ce = state.cardEdit;
  if (!ce) return;
  const t = e.target, d = ce.draft;
  if (t.name === 'key') d.key = t.value;
  else if (t.name === 'decl') d.decl = t.value;
  else if (t.name === 'impl') d.impl = t.value;
  else if (t.dataset.ef) { t.checked ? d.types.add(t.dataset.ef) : d.types.delete(t.dataset.ef); }
  const pos = t.selectionStart;
  renderCards();
  const again = $(`[data-card="${ce.resIdx}"] input[name="${t.name}"]`);
  if (again && t.type === 'text') { again.focus(); try { again.setSelectionRange(pos, pos); } catch (err) { /* ignore */ } }
});
$('#cards').addEventListener('keydown', e => {
  const ce = state.cardEdit;
  if (!ce) return;
  if (e.key === 'Enter' && e.target.tagName === 'INPUT') { e.preventDefault(); e.stopPropagation(); saveCardEdit(); }
  else if (e.key === 'Escape') { e.stopPropagation(); cancelCardEdit(); }
});
function saveCardEdit() {
  const ce = state.cardEdit;
  if (!ce) return;
  const v = validateDraft(ce.draft);
  if (v.errs.length) return;
  const res = resList()[ce.resIdx];
  const newKey = ce.draft.key.trim();
  const dup = resList().some((x, i) => i !== ce.resIdx && x.key === newKey && (x.decl ?? '') === (v.decl ? v.decl.text : ''));
  if (dup) { toast('资源（key 与声明）重复', 'err'); return; }
  const before = snapshot();
  const oldKey = res.key;
  if (newKey !== oldKey) renameKey(ce.resIdx, newKey);
  res.type = normalizeTypes([...ce.draft.types]);
  res.decl = v.decl ? v.decl.text : null;
  res.impl = v.impl ? v.impl.text : null;
  /* 选中的资源被改名（或其字段被改名）时，焦点跟着新 key 走 */
  const fk = state.view.focusKey;
  if (fk != null) {
    if (fk === oldKey) state.view.focusKey = newKey;
    else if (fk.startsWith(oldKey + '.')) state.view.focusKey = newKey + fk.slice(oldKey.length);
  }
  pushUndo(`编辑资源 ${newKey}`, before);
  state.cardEdit = null;
  rebuild(); renderAll();
}
$('#cards').addEventListener('click', e => {
  const card = e.target.closest('[data-card]');
  const r = card ? +card.dataset.card : null;
  const col = e.target.closest('[data-collapse]');
  if (col) { const root = +col.dataset.collapse; const s = state.view.collapsedRoots; s.has(root) ? s.delete(root) : s.add(root); renderCards(); return; }
  const more = e.target.closest('[data-more-uses]');
  if (more) { expandedCards.add(+more.dataset.moreUses); renderCards(); return; }
  const use = e.target.closest('[data-use]');
  if (use) { openUseFromChip(use.dataset.use); return; }
  const ml = e.target.closest('[data-member-ln]');
  if (ml) {
    const [path, line] = splitLast(ml.dataset.memberLn);
    /* 切换成员是异步的（可能要加载源码）：等它完成后再跳转，否则会按旧成员的索引定位 */
    const go = () => jumpToLine(+line);
    if (path !== state.member) switchMember(path).then(go); else go();
    return;
  }
  const ln = e.target.closest('[data-ln]');
  if (ln) { jumpToLine(+ln.dataset.ln); return; }
  const ed = e.target.closest('[data-edit]');
  if (ed) { startCardEdit(+ed.dataset.edit); return; }
  const es = e.target.closest('[data-esave]');
  if (es) { saveCardEdit(); return; }
  const ec = e.target.closest('[data-ecancel]');
  if (ec) { cancelCardEdit(); return; }
  const ecp = e.target.closest('[data-ecreate-parent]');
  if (ecp) {
    const ce = state.cardEdit; const key = ce.draft.key.trim(); const parent = key.slice(0, key.lastIndexOf('.'));
    const v = validateDraft(ce.draft); const before = snapshot(); ensureResource(parent, ce.draft.types, v.decl, v.impl); pushUndo(`创建父资源 ${parent}`, before);
    rebuild(); renderCards(); return;
  }
  const del = e.target.closest('[data-delete]');
  if (del) { state.cardEdit = null; state.cardDelete = +del.dataset.delete; renderCards(); return; }
  const dok = e.target.closest('[data-delete-ok]');
  if (dok) { const before = snapshot(); const key = state.index.key[+dok.dataset.deleteOk]; deleteResource(+dok.dataset.deleteOk); pushUndo(`删除资源 ${key}`, before); state.cardDelete = null; rebuild(); renderAll(); return; }
  const dc = e.target.closest('[data-delete-cancel]');
  if (dc) { state.cardDelete = null; renderCards(); return; }
  if (card && !e.target.closest('a, button, input, .eform')) {
    const key = state.index.key[r];
    state.view.focusKey = state.view.focusKey === key ? null : key;
    applyFocusClasses(); renderCards(); renderCodeHeader();
  }
});
function splitLast(s) { const i = s.lastIndexOf(':'); return [s.slice(0, i), s.slice(i + 1)]; }
/* 使用点 chip / 待确认条目 → 跳到行并打开弹层（编辑态）。跨成员时先等成员切换完成，再读新成员的索引 */
async function openUseFromChip(ref) {
  const [path, line] = splitLast(ref);
  if (path !== state.member) await switchMember(path);
  const n = +line;
  const entries = state.index.usesByLine.get(n) || [];
  const refLoc = locOf(path, n);
  const target = entries.find(u => u.resIdx != null && resList()[u.resIdx].use.some(x => x.line === refLoc)) || entries[0];
  jumpToLine(n);
  openPopup({ line: n, useRes: target ? target.resIdx : null });
}
/* ======================================================================
   13. JSON 编辑器（§4.9）
   ====================================================================== */
const jsonText = $('#jsonText'), jsonPane = $('#jsonPane'), jsonStatus = $('#jsonStatus');
function setMode(mode) {
  if (mode === state.view.mode) return;
  if (mode === 'json') {
    if (!state.unit) return;
    closePopup();
    state.cardEdit = null;
    state.view.mode = 'json';
    state.json = { parse: null, errors: [] };
    jsonText.value = canonicalText(sortedCopy(state.data));
    codeScroll.hidden = true;
    jsonPane.hidden = false;
    validateJsonText();
    jsonText.focus();
    jsonText.setSelectionRange(0, 0);
  } else {
    state.view.mode = 'code';
    state.json = null;
    jsonPane.hidden = true;
    codeScroll.hidden = false;
    renderAll();
    codeScroll.focus({ preventScroll: true });
  }
  renderModeCtl();
}
const validateJsonDebounced = debounce(validateJsonText, 150);
function validateJsonText() {
  const j = state.json;
  if (!j) return;
  const text = jsonText.value;
  let parsed;
  try { parsed = JSON.parse(text); } catch (e) {
    const pos = /position (\d+)/.exec(e.message);
    let where = '';
    if (pos) { const p = +pos[1]; const before = text.slice(0, p); where = `第 ${before.split('\n').length} 行第 ${p - before.lastIndexOf('\n')} 列：`; }
    jsonStatus.className = 'json-status err';
    jsonStatus.innerHTML = `<div>JSON 语法错误：${esc(where + e.message)}</div>`;
    $('#jsonApply').disabled = true; $('#jsonDiff').textContent = ''; j.parse = null;
    return;
  }
  const v = validateData(parsed, validationCtx());
  j.parse = parsed; j.errors = v.errors;
  let html = '';
  if (v.errors.length) html += `<div>${v.errors.length} 个校验错误</div>` + v.errors.map(e => `<div>• ${esc(e)}</div>`).join('');
  if (v.warnings.length) html += `<div>${v.warnings.length} 个警告</div>` + v.warnings.slice(0, 30).map(w => `<div>• ${esc(w)}</div>`).join('');
  if (!html) html = '<div>校验通过</div>';
  jsonStatus.className = 'json-status ' + (v.errors.length ? 'err' : v.warnings.length ? 'warn' : 'ok');
  jsonStatus.innerHTML = html;
  const same = JSON.stringify(parsed) === JSON.stringify(sortedCopy(state.data));
  const n = same ? 0 : diffLineCount(canonicalText(sortedCopy({ ...parsed, share_list: parsed.share_list || [] })), canonicalText(sortedCopy(state.data)));
  $('#jsonDiff').textContent = n ? `与界面数据有 ${n} 处差异` : '与界面数据一致';
  $('#jsonApply').disabled = v.errors.length > 0;
}
/* 应用：把 share_list 写入状态，记一个撤销步骤，切回代码模式。成功返回 true */
function applyJson() {
  const j = state.json;
  if (!j) return true;
  if (!j.parse) { validateJsonText(); return false; }
  if (j.errors.length) return false;
  if (!Array.isArray(j.parse.share_list)) { toast('share_list 必须是数组', 'err'); return false; }
  const changed = !sameShareList(j.parse.share_list, state.data.share_list)
    || ('confirmed' in j.parse) !== ('confirmed' in state.data) || normConfirmed(j.parse.confirmed) !== normConfirmed(state.data.confirmed);
  if (changed) {
    const before = snapshot();
    state.data.share_list = clone(j.parse.share_list);
    if ('confirmed' in j.parse) state.data.confirmed = clone(j.parse.confirmed); else delete state.data.confirmed;   // 编辑器里删掉 confirmed 键 = 清空
    pushUndo('编辑 JSON', before);
  }
  state.json = null;
  state.view.mode = 'code';
  jsonPane.hidden = true;
  codeScroll.hidden = false;
  rebuild(); renderAll(); renderModeCtl();
  return true;
}

/* ======================================================================
   14. 动作：打开单元、成员切换、保存、审阅、任务、导航
   ====================================================================== */
async function ensureSource(path) {
  if (state.source.has(path)) return;
  try {
    const resp = await API.get('/api/source?path=' + q(path));
    state.source.set(path, { lines: resp.lines, plain: resp.lines.map(htmlToText), nlines: resp.nlines });
    while (state.source.size > 6) state.source.delete(state.source.keys().next().value);   // LRU
  } catch (e) {
    state.source.set(path, { lines: ['<span class="c1">/* 无法加载源码：' + esc(e.message) + ' */</span>'], plain: [''], nlines: 1, error: e.message });
  }
}
async function openUnit(path, opts = {}) {
  if (!path) return false;
  if (state.unit && state.unit.unit === path && !opts.reload && (!opts.member || opts.member === state.member)) return true;
  if (state.save.dirty) {
    const choice = await askDiscard();
    if (choice === 'cancel') return false;
    if (choice === 'save') { if (!(await save([], []))) return false; }
  }
  let resp;
  try { resp = await API.get('/api/unit?path=' + q(path)); }
  catch (e) { toast('无法打开：' + e.message, 'err'); return false; }
  await loadUnit(resp, opts);
  return true;
}
async function loadUnit(resp, opts = {}) {
  state.unit = {
    unit: resp.unit, members: resp.members || [], dir_unit: !!resp.dir_unit, exists: !!resp.exists,
    nlines: resp.nlines || {},
    races: resp.races || [], hints: resp.hints || {}, notes: resp.notes || [], errors: resp.errors || [], warnings: resp.warnings || [],
    todo: resp.todo || null,   // 待确认清单（带 id 与确认状态）；旧服务端没有
    review_state: resp.review_state || null,   // 审阅状态明细（reviewstate.py）；旧服务端没有
  };
  state.data = clone(resp.data);
  state.loadedShareList = clone(resp.data.share_list);
  state.savedShareList = clone(resp.data.share_list);
  state.savedConfirmed = 'confirmed' in resp.data ? clone(resp.data.confirmed) : null;
  state.undo = []; state.redo = [];
  state.popup = null; popupEl.hidden = true; popupEl.innerHTML = '';
  state.cardEdit = null; state.cardDelete = null;
  state.serverErrors = (resp.errors || []).slice();   // 打开时服务端已发现的错误：显示并阻止保存，首次编辑后以客户端校验为准
  state.save.dirty = false; state.save.lastError = null;
  Object.assign(state.view, { focusKey: null, activeLine: null, scrollTop: 0, scrollLeft: 0, mode: opts.mode || 'code' });
  state.view.collapsedRoots = new Set();
  state.json = null;
  hintsBannerClosed = false; expandedCards.clear();
  jsonPane.hidden = true; codeScroll.hidden = false;
  const remembered = store.get('sl.dir.member', null);
  let member = opts.member || resp.member || resp.members[0];
  if (resp.dir_unit && !opts.member && remembered && resp.members.includes(remembered)) member = remembered;
  state.member = member;
  await ensureSource(member);
  tokenCache.clear();
  initCodeBody();
  rebuild();
  renderAll();
  renderFileList();
  codeScroll.scrollTop = resp.dir_unit ? (state.view.dirScroll[member] || 0) : 0;
  updateWindow();
  scrollListToCurrent();
  store.set('sl.lastUnit', resp.unit);
  history.replaceState(null, '', '#path=' + encodeURIComponent(resp.unit));
}
async function switchMember(path, opts = {}) {
  if (!state.unit || path === state.member) return;
  state.view.dirScroll[state.member] = codeScroll.scrollTop;
  state.member = path;
  state.popup = null; popupEl.hidden = true; popupEl.innerHTML = '';
  state.cardEdit = null; state.cardDelete = null;
  state.view.focusKey = null; state.view.activeLine = null;
  store.set('sl.dir.member', path);
  await ensureSource(path);
  tokenCache.clear();
  initCodeBody();
  rebuild();
  renderAll();
  codeScroll.scrollTop = state.view.dirScroll[path] || 0;
  updateWindow();
}
async function refreshUnits(quiet = true) {
  try {
    const resp = await API.get('/api/units');
    state.branch = resp.branch;
    state.units = resp.units;
    /* 标记审阅后的提交还没完成时，服务端仍会报"审阅后有改动"：保持本地的已审阅显示，等任务结束再校准 */
    if (state.pendingReviewJob != null && state.unit) updateUnitSummary(state.unit.review_state);
    renderTopbar(); renderFileList();
    if (state.units.some(u => u.warnings == null)) setTimeout(() => refreshUnits(true), 5000);
  } catch (e) {
    if (!quiet) toast('无法获取文件列表：' + e.message, 'err');
  }
}
/* §6.5 保存流程 */
async function save(mark = [], unmark = [], opts = {}) {
  if (!state.unit || state.save.saving) return false;
  if (state.index && state.index.clientErrors.length) { toast('有校验错误，修正后才能保存', 'err'); showTab('todo'); return false; }
  if (state.view.mode === 'json' && !applyJson()) { toast('JSON 有错误，请先修正', 'err'); return false; }
  if (!state.save.dirty && !mark.length && !unmark.length && !opts.force) return true;
  /* 从现在起到结束都在"保存中"：顶栏立即给出反馈，第二次 Ctrl+S 不会并发保存 */
  state.save.saving = true; state.save.phase = 'check';
  renderTopbar();
  try {
    /* §6.6 并发修改检测：请求失败不阻止保存；用户的选择在 try 之外执行，异常不会被当成"继续覆盖" */
    let resp = null;
    try { resp = await API.get('/api/unit?path=' + q(state.unit.unit)); } catch (e) { resp = null; }
    if (resp) {
      const same = JSON.stringify(resp.data.share_list) === JSON.stringify(state.loadedShareList);
      const appeared = resp.exists && !state.unit.exists;
      if (!same || appeared) {
        let choice = 'cancel';
        try {
          choice = await showModal(appeared
            ? { title: '草稿已生成，是否加载草稿？', body: '磁盘上现在已有这个单元的 share_list.json。', buttons: [{ label: '加载草稿', value: 'reload' }, { label: '覆盖保存', value: 'overwrite', kind: 'primary' }, { label: '取消', value: 'cancel' }] }
            : { title: '文件在磁盘上已被其他进程修改。', body: '要覆盖磁盘上的版本，还是放弃本地修改重新加载？', buttons: [{ label: '覆盖保存', value: 'overwrite', kind: 'primary' }, { label: '重新加载（丢弃本地修改）', value: 'reload' }, { label: '取消', value: 'cancel' }] });
        } catch (e) { choice = 'cancel'; }
        if (choice !== 'overwrite') {
          if (choice === 'reload') {
            state.save.dirty = false;
            try { await loadUnit(resp, {}); toast('已重新加载'); } catch (e) { toast('重新加载失败：' + e.message, 'err'); }
          }
          return false;
        }
      }
    }
    state.save.phase = 'put';
    renderTopbar();
    const put = await API.put('/api/unit', { unit: state.unit.unit, data: state.data, mark_reviewed: mark, unmark_reviewed: unmark });
    state.data = put.data;                                   // 服务端已排序、去重；标记审阅时 confirmed 已含全部待确认项
    state.loadedShareList = clone(put.data.share_list);
    state.savedShareList = clone(put.data.share_list);
    state.savedConfirmed = 'confirmed' in put.data ? clone(put.data.confirmed) : null;
    state.save.dirty = false; state.save.lastError = null; state.serverErrors = [];
    state.unit.exists = true;
    if (put.todo) state.unit.todo = put.todo;                // 保存后重新计算的待确认清单：已确认项立即消失
    if (put.review_state) state.unit.review_state = put.review_state;   // 保存后的审阅状态是准的（普通保存不改 reviewed_at → 已审阅文件变为"审阅后有改动"）
    /* 刚标记审阅时，响应里的状态仍是"审阅后有改动"（标注改动与审阅记录都还未提交，reviewstate 把它算作改动）；
       提交完成后才算已审阅。所以标记保存后先按已审阅显示，等提交任务结束再以服务端为准 */
    state.pendingReviewJob = mark.length && put.job ? put.job.id : null;
    if (mark.length) {
      const opt = Object.assign({}, put.review_state || {}, { reviewed: true, flag: true, stale: false, changed_at: null, uncommitted: true });
      if (state.unit.dir_unit) {
        opt.members = Object.assign({}, opt.members || {}, { [state.member]: { reviewed: true, stale: false, changed_at: null } });
        opt.reviewed = state.unit.members.every(m => opt.members[m] && opt.members[m].reviewed);
      }
      state.unit.review_state = opt;
    }
    state.job = put.job;
    startJobPolling();
    if (state.view.mode === 'json') setMode('code');
    rebuild(); renderAll();
    updateUnitSummary(state.unit.review_state);
    toast('已保存，已加入提交队列', 'ok');
    setTimeout(() => refreshUnits(true), 500);
    if (!mark.length) refreshServerChecks();   // 服务端独有的警告（变量清单等）按新文件重算，不等重新打开；标记保存的等提交任务结束（见 pollJobs）
    return true;
  } catch (e) {
    if (e.status === 400 && e.payload && Array.isArray(e.payload.errors)) {
      state.serverErrors = e.payload.errors;
      toast(`保存被拒绝：${e.payload.errors.length} 个校验错误`, 'err');
      rebuild(); renderAll(); showTab('todo');
    } else {
      toast('保存失败：' + e.message, 'err');
      state.save.lastError = e.message;
    }
    return false;
  } finally {
    state.save.saving = false; state.save.phase = null;
    renderTopbar();
  }
}
/* 保存后向服务端重新取校验结果（check_file 含客户端算不了的变量清单警告）和待确认清单 */
async function refreshServerChecks() {
  const unit = state.unit && state.unit.unit;
  try {
    const resp = await API.get('/api/unit?path=' + q(unit));
    if (!state.unit || state.unit.unit !== unit) return;
    state.unit.warnings = resp.warnings || [];
    state.unit.errors = resp.errors || [];
    state.unit.nlines = resp.nlines || state.unit.nlines;
    if (resp.todo) state.unit.todo = resp.todo;
    if (resp.review_state) state.unit.review_state = resp.review_state;
    if (!state.save.dirty && !state.save.saving) {
      state.serverErrors = resp.errors || [];
      const u = currentUnitSummary();
      if (u) updateUnitSummary(resp.review_state);
      rebuild(); renderAll(); renderFileList();
    }
  } catch (e) { /* 静默：下次打开时重算 */ }
}
function updateUnitSummary(rs) {
  const u = currentUnitSummary();
  if (!u) return;
  const d = state.data;
  /* 审阅状态以服务端为准：reviewed = 算已审阅，reviewed_stale / changed_at 说明审阅后被改动；目录单元只列仍算已审阅的成员 */
  u.exists = true;
  u.reviewed = rs ? !!rs.reviewed : !!d.reviewed;
  u.reviewed_stale = rs ? !!rs.stale : false;
  u.changed_at = rs ? rs.changed_at || null : null;
  u.reviewed_at = d.reviewed_at;
  u.reviewed_members = rs && rs.members ? Object.keys(rs.members).filter(m => rs.members[m] && rs.members[m].reviewed).sort() : Object.keys(d.reviewed_members || {}).sort();
  u.races_covered = state.index.raceStatus.filter(s => s.covered).length;
  u.races = state.unit.races.length;
  /* 列表角标只数尚未确认的条目（与服务端 /api/units 的口径一致） */
  const c = state.unit.todo ? state.unit.todo.counts : null;
  u.a_uses = c ? c.a_uses : resList().reduce((a, r) => a + r.use.filter(x => x.op.includes('A')).length, 0);
  u.uncertain = c ? c.notes : u.uncertain;
  if (c) u.warnings = c.warnings;
  if (u.todo != null) u.todo = u.a_uses + u.uncertain + (u.warnings || 0);
}
/* §6.7 提交任务轮询 */
function startJobPolling() {
  stopJobPolling();
  pollJobs();
  state.jobPollTimer = setInterval(pollJobs, 2000);
}
function stopJobPolling() { if (state.jobPollTimer) clearInterval(state.jobPollTimer); state.jobPollTimer = null; }
async function pollJobs() {
  try {
    const resp = await API.get('/api/jobs');
    const jobs = resp.jobs || [];
    const done = jobs.filter(j => j.state === 'done').pop();
    if (done) state.lastDoneTime = done.time;
    /* The job being waited for may belong to the unit just left (marking reviewed
       auto-advances to the next file): follow it by id, whatever unit is open now. */
    if (state.job) {
      const tracked = jobs.find(j => j.id === state.job.id);
      if (tracked) state.job = tracked;
    }
    const mine = state.unit ? jobs.filter(j => j.json === state.unit.unit) : [];
    const latest = mine.slice(-1)[0];
    if (latest && (!state.job || latest.id > state.job.id)) state.job = latest;
    if (state.job && ['done', 'skipped', 'failed'].includes(state.job.state)) {
      stopJobPolling();
      /* 标记审阅后的提交已完成：以服务端重新判定的审阅状态为准（提交记录了审阅 → 已审阅） */
      if (state.pendingReviewJob != null && state.job.id === state.pendingReviewJob) { state.pendingReviewJob = null; refreshUnits(true); refreshServerChecks(); }
    }
  } catch (e) { /* 静默，下次再试 */ }
  renderPills(); renderStatus();
}
async function retryJob(id) {
  const job = state.job;
  if (job && job.id === id && /^committed/.test(job.message || '')) {
    try { const resp = await API.post('/api/retry-push', { job: id }); state.job = resp.job; startJobPolling(); toast('已重新加入推送队列'); }
    catch (e) { toast('重试失败：' + e.message, 'err'); }
    return;
  }
  const ok = await save([], [], { force: true });
  if (ok && state.job && state.job.state === 'skipped') toast('没有改动需要提交；推送失败请联系维护者手动推送', 'warn');
}
/* §5.10 标记已审阅 */
async function markReviewed(member = state.member) {
  if (!state.unit) return;
  if (state.index.clientErrors.length) { toast('有校验错误，修正后才能标记', 'err'); showTab('todo'); return; }
  const ok = await save([member], []);
  if (ok && state.list.autoAdvance) nextUnreviewed();
  return ok;
}
async function unmarkReviewed(member) { await save([], [member]); }
async function markAllMembers() {
  const rsAll = state.unit.review_state;
  const remaining = state.unit.members.filter(m => rsAll && rsAll.members ? !(rsAll.members[m] && rsAll.members[m].reviewed) : !(state.data.reviewed_members || {})[m]);
  const ok = await showModal({ title: '标记全部成员已审阅？', body: `将把 ${remaining.length} 个尚未审阅的成员文件一并标记为已审阅（一次提交）。`, buttons: [{ label: '取消', value: false }, { label: '全部标记', value: true, kind: 'primary' }] });
  if (ok) await save(state.unit.members, []);
}
/* §5.9 下一个未审阅 */
function nextUnreviewedTargets() {
  const cur = state.unit ? state.unit.unit : null;
  let list = state.units;
  if (state.list.suite) list = list.filter(u => u.suite === state.list.suite);
  const ok = u => !u.reviewed && (u.exists || state.list.nextIncludeMissing);
  const i = list.findIndex(u => u.json === cur);
  return [...list.slice(i + 1).filter(ok), ...list.slice(0, i + 1).filter(ok)];
}
async function nextUnreviewed() {
  const t = nextUnreviewedTargets()[0];
  if (!t) {
    const scope = state.list.suite;
    if (scope) toast(`「${scope}」套件中没有未审阅的文件了（可清除范围后再找）`);
    else toast(state.units.every(u => u.reviewed) ? '全部文件都已审阅' : '没有未审阅的文件了');
    return;
  }
  await openUnit(t.json);
}
/* 上一个 / 下一个文件：列表顺序，受筛选与搜索影响 */
function visibleUnits() {
  const { filter, search } = state.list;
  return state.units.filter(u => unitMatchesFilter(u, filter) && unitMatchesSearch(u, search));
}
async function prevNext(delta) {
  const list = visibleUnits();
  if (!list.length) return;
  const cur = state.unit ? list.findIndex(u => u.json === state.unit.unit) : -1;
  const n = cur < 0 ? (delta > 0 ? list[0] : list[list.length - 1]) : list[(cur + delta + list.length) % list.length];
  if (n) await openUnit(n.json);
}
function showTab(t) { state.view.rightTab = t; renderTabs(); }
function moveActive(delta) {
  const src = currentSource();
  if (!src) return;
  let n = (state.view.activeLine || 0) + delta;
  n = Math.max(1, Math.min(src.nlines, n));
  const r = lineRect(n);
  if (r.top < codeScroll.offsetTop) codeScroll.scrollTop = (n - 1) * ROW_H;
  else if (r.bottom > codeScroll.offsetTop + codeScroll.clientHeight) codeScroll.scrollTop = n * ROW_H - codeScroll.clientHeight + 0;
  updateWindow();
  setActiveLine(n);
}

/* 模态框（§4.10） */
function showModal({ title, body, buttons }) {
  return new Promise(resolve => {
    const mask = $('#modal'), box = $('.modal', mask);
    box.innerHTML = `<h3>${esc(title)}</h3>${body ? `<p>${esc(body)}</p>` : ''}<div class="btns">${buttons.map((b, i) => `<button class="btn ${b.kind || ''}" data-i="${i}">${esc(b.label)}</button>`).join('')}</div>`;
    mask.hidden = false; state.modalOpen = true;
    const ac = new AbortController();   // 关闭时一次性移除全部监听
    const finish = v => { mask.hidden = true; state.modalOpen = false; box.innerHTML = ''; ac.abort(); resolve(v); };
    const onKey = e => {
      if (e.key === 'Escape') { e.stopPropagation(); finish('cancel'); }
      else if (e.key === 'Enter') { e.stopPropagation(); const p = buttons.find(b => b.kind === 'primary'); finish(p ? p.value : 'cancel'); }
    };
    document.addEventListener('keydown', onKey, { capture: true, signal: ac.signal });
    box.addEventListener('click', e => { const b = e.target.closest('[data-i]'); if (b) finish(buttons[+b.dataset.i].value); }, { signal: ac.signal });
    mask.addEventListener('click', e => { if (e.target === mask) finish('cancel'); }, { signal: ac.signal });
    const first = box.querySelector('.btn.primary') || box.querySelector('.btn');
    if (first) first.focus();
  });
}
function askDiscard() {
  return showModal({ title: '当前文件有未保存的修改', body: '切换文件前要先处理这些修改。', buttons: [
    { label: '保存并继续', value: 'save', kind: 'primary' }, { label: '放弃修改', value: 'discard', kind: 'danger' }, { label: '取消', value: 'cancel' }] });
}
/* toast */
function toast(msg, kind = '') {
  const host = $('#toasts');
  const el = document.createElement('div');
  el.className = 'toast ' + kind;
  el.textContent = msg;
  host.append(el);
  while (host.children.length > 3 && host.firstChild) host.firstChild.remove();
  setTimeout(() => el.remove(), 4000);
}

/* 主题（§3.1）与左右栏宽度（§2.1） */
const THEME_TEXT = { light: '浅色', dark: '深色', system: '跟随系统' };
function themeMode() { return store.get('sl.theme', 'system') || 'system'; }
function themeIcon() { return { light: 'sun', dark: 'moon', system: 'auto' }[themeMode()]; }
function applyTheme() { document.documentElement.dataset.theme = themeMode(); }
function cycleTheme() {
  const order = ['light', 'dark', 'system'];
  const next = order[(order.indexOf(themeMode()) + 1) % order.length];
  store.set('sl.theme', next);
  applyTheme();
  renderTopbar();
}
let leftW = Math.min(420, Math.max(220, store.get('sl.layout.left', 280)));
let rightW = Math.min(520, Math.max(300, store.get('sl.layout.right', 372)));
function applyWidths() {
  const app = $('#app');
  app.style.setProperty('--left-w', leftW + 'px');
  app.style.setProperty('--right-w', rightW + 'px');
  requestAnimationFrame(updateWindow);
}
function initSplitters() {
  applyWidths();
  for (const [id, side, min, max] of [['splitL', 'left', 220, 420], ['splitR', 'right', 300, 520]]) {
    const el = $('#' + id);
    let dragging = false, startX = 0, startW = 0, guide = null;
    const move = e => {
      const dx = e.clientX - startX;
      const w = Math.min(max, Math.max(min, startW + (side === 'left' ? dx : -dx)));
      if (side === 'left') leftW = w; else rightW = w;
      const app = $('#app').getBoundingClientRect();
      guide.style.left = (side === 'left' ? app.left + leftW : app.right - rightW) + 'px';
    };
    el.addEventListener('pointerdown', e => {
      dragging = true; startX = e.clientX; startW = side === 'left' ? leftW : rightW;
      el.setPointerCapture(e.pointerId); el.classList.add('dragging');
      guide = document.createElement('div'); guide.className = 'guide'; document.body.append(guide); move(e);
    });
    el.addEventListener('pointermove', e => { if (dragging) move(e); });
    const up = e => {
      if (!dragging) return;
      dragging = false; el.classList.remove('dragging'); el.releasePointerCapture(e.pointerId); guide.remove();
      applyWidths(); store.set('sl.layout.' + side, side === 'left' ? leftW : rightW);
    };
    el.addEventListener('pointerup', up); el.addEventListener('pointercancel', up);
  }
}
/* ======================================================================
   15. 事件、快捷键（§5.12）、启动
   ====================================================================== */
const isTyping = e => !!(e.target && e.target.closest && e.target.closest('input, textarea, select, [contenteditable], datalist'));
function closeMenus() { $('#settingsMenu').hidden = true; $('#markMenu').hidden = true; }
function renderSettingsMenu() {
  $('#settingsMenu').innerHTML = `
    <label><input type="checkbox" data-set="autoAdvance" ${state.list.autoAdvance ? 'checked' : ''}>标记后自动跳到下一个未审阅</label>
    <label><input type="checkbox" data-set="nextIncludeMissing" ${state.list.nextIncludeMissing ? 'checked' : ''}>「下一个未审阅」包含尚未生成的文件</label>
    <div class="note">布局、主题与此设置保存在浏览器本地；标注数据只保存在服务端。</div>`;
}
function renderMarkMenu() {
  const rs = reviewedState();
  const dir = isDirUnit();
  let html = '';
  const save = state.save.dirty ? '保存并' : '';  // every mark action also saves and commits
  if (dir) {
    const cur = memberReviewState(state.member);
    if (cur.stale) html += `<div class="note">审阅之后有改动${cur.changedAt ? '（' + esc(fmtIso(cur.changedAt)) + '）' : ''}，不再算已审阅</div>`;
    html += `<button data-mark="current">${cur.flag ? `${save}重新标记当前文件${cur.stale ? '已审阅' : '（刷新时间）'}` : `${save}标记当前文件已审阅`}</button>`;
    if (cur.flag) html += `<button class="danger" data-unmark="current">取消当前文件的已审阅</button>`;   // 文件标记仍为真
    const rsAll = state.unit.review_state;
    const doneCount = rsAll && rsAll.members ? state.unit.members.filter(m => rsAll.members[m] && rsAll.members[m].reviewed).length : Object.keys(state.data.reviewed_members || {}).length;
    html += `<button data-mark="all">${save}标记全部成员已审阅（${doneCount}/${state.unit.members.length}）</button>`;
    if (Object.keys(state.data.reviewed_members || {}).length) html += `<button class="danger" data-unmark="all">取消全部成员的已审阅</button>`;
  } else if (rs.flag) {   // 已审阅，或审阅后有改动（标记仍为真）
    if (rs.stale) html += `<div class="note">审阅之后有改动${rs.changedAt ? '（' + esc(fmtIso(rs.changedAt)) + '）' : ''}，不再算已审阅</div>`;
    html += `<button data-mark="current">${save}重新标记${rs.stale ? '已审阅' : '（刷新时间）'}</button><button class="danger" data-unmark="current">取消已审阅</button>`;
  } else html = `<button data-mark="current">${save}标记已审阅</button>`;
  $('#markMenu').innerHTML = html;
}
function bindEvents() {
  /* ---- 文件列表 ---- */
  $('#filters').addEventListener('click', e => {
    const b = e.target.closest('button'); if (!b) return;
    state.list.filter = b.dataset.f;
    $$('#filters button').forEach(x => x.classList.toggle('on', x === b));
    renderFileList();
  });
  $('#q').addEventListener('input', debounce(() => { state.list.search = $('#q').value.trim(); renderFileList(); }, 150));
  $('#q').addEventListener('keydown', e => { if (e.key === 'Escape') { $('#q').value = ''; state.list.search = ''; renderFileList(); $('#q').blur(); e.stopPropagation(); } });
  $('#btnNextUnreviewed').addEventListener('click', nextUnreviewed);
  $('#flist').addEventListener('click', e => {
    const head = e.target.closest('.suite-head');
    if (head) { const s = head.dataset.suite; const c = state.list.collapsed; c.has(s) ? c.delete(s) : c.add(s); renderFileList(); return; }
    const row = e.target.closest('.row');
    if (row) openUnit(row.dataset.json);
  });
  $('#suites').addEventListener('click', e => { const seg = e.target.closest('.seg'); if (seg) setSuiteScope(seg.dataset.suite); });
  $('#scopeClear').addEventListener('click', () => { state.list.suite = null; renderScope(); renderFileList(); });
  /* ---- 顶栏 ---- */
  $('#btnUndo').addEventListener('click', undo);
  $('#btnRedo').addEventListener('click', redo);
  $('#btnPrev').addEventListener('click', () => prevNext(-1));
  $('#btnNext').addEventListener('click', () => prevNext(1));
  $('#modeCtl').addEventListener('click', e => { const b = e.target.closest('button'); if (b) setMode(b.dataset.mode); });
  $('#btnTheme').addEventListener('click', cycleTheme);
  $('#btnSave').addEventListener('click', () => save());
  $('#btnMark').addEventListener('click', () => {
    const rs = reviewedState();
    if (!state.unit) return;
    if (!rs.flag) { markReviewed(); return; }   // 从未标记过：直接标记；已审阅或审阅后有改动（标记仍为真）：菜单里重新标记 / 取消
    renderMarkMenu(); const m = $('#markMenu'); m.hidden = !m.hidden;
  });
  $('#markMenu').addEventListener('click', e => {
    const b = e.target.closest('button'); if (!b) return;
    closeMenus();
    if (b.dataset.mark === 'all') markAllMembers();
    else if (b.dataset.mark) markReviewed();
    else if (b.dataset.unmark === 'all') save([], state.unit.members.slice());
    else if (b.dataset.unmark) unmarkReviewed(state.member);
  });
  $('#btnSettings').addEventListener('click', () => { renderSettingsMenu(); const m = $('#settingsMenu'); m.hidden = !m.hidden; });
  $('#settingsMenu').addEventListener('change', e => {
    const k = e.target.dataset.set; if (!k) return;
    state.list[k] = e.target.checked; saveSettings(); renderProgress();
  });
  document.addEventListener('click', e => { if (!e.target.closest('.menu-anchor')) closeMenus(); });
  $('#pills').addEventListener('click', e => { const b = e.target.closest('[data-retry]'); if (b) retryJob(+b.dataset.retry); });
  /* ---- 代码区头部 ---- */
  $('#crumbs').addEventListener('click', e => { const s = e.target.closest('.suite'); if (s) setSuiteScope(s.dataset.suite); });
  $('#members').addEventListener('click', e => { const b = e.target.closest('[data-member]'); if (b) switchMember(b.dataset.member); });
  $('#levels').addEventListener('click', e => {
    const b = e.target.closest('button'); if (!b) return;
    state.view.levelMax = +b.dataset.lv;
    renderCodeHeader(); rerenderWindow(); applyFocusClasses(); renderCards();
  });
  $('#legend').addEventListener('click', e => {
    const lg = e.target.closest('.lg'); if (!lg) return;
    const key = lg.dataset.key;
    state.view.focusKey = state.view.focusKey === key ? null : key;
    applyFocusClasses(); renderCards(); renderCodeHeader();
  });
  $('#jump').addEventListener('keydown', e => {
    if (e.key === 'Enter') { const n = parseInt($('#jump').value, 10); if (n) { jumpToLine(n); $('#jump').value = ''; $('#jump').blur(); } }
    else if (e.key === 'Escape') { $('#jump').value = ''; $('#jump').blur(); }
  });
  $('#banners').addEventListener('click', e => {
    if (e.target.closest('[data-close]')) { hintsBannerClosed = true; renderBanners(); return; }
    if (e.target.closest('[data-goto="todo"]')) showTab('todo');
  });
  /* ---- 代码区手势（§5.1–5.4） ---- */
  codeScroll.addEventListener('mousedown', e => { if (state.popup && !e.target.closest('.g-ln, .chip-op')) closePopup(); });
  codeScroll.addEventListener('click', e => {
    const line = e.target.closest('.line'); if (!line) return;
    const n = +line.dataset.line;
    const ln = e.target.closest('.g-ln');
    const chip = e.target.closest('.chip-op');
    if (ln) { openPopup({ line: n }); return; }
    if (chip) { openPopup({ line: n, useRes: chip.dataset.res ? +chip.dataset.res : null }); return; }
    /* 点击 token：选中/取消该资源；点击其他代码文本：清除选中（§5.4） */
    const tok = e.target.closest('.tok');
    if (tok) {
      const cls = [...tok.classList].find(c => c.startsWith('res-'));
      const resIdx = state.index ? state.index.order.find(i => 'res-' + state.index.color[i] === cls) : null;
      state.view.focusKey = resIdx != null && state.view.focusKey !== state.index.key[resIdx] ? state.index.key[resIdx] : null;
    } else state.view.focusKey = null;
    applyFocusClasses(); renderCards(); renderCodeHeader();
    /* 列号：按点击位置反查文本偏移 */
    let col = null;
    if (document.caretRangeFromPoint && e.target.closest('.code')) {
      const caret = document.caretRangeFromPoint(e.clientX, e.clientY);
      const code = line.querySelector('.code');
      if (caret && code && code.contains(caret.startContainer)) {
        const r = document.createRange(); r.setStart(code, 0); r.setEnd(caret.startContainer, caret.startOffset);
        const text = r.toString(); col = text.length - text.lastIndexOf('\n');
      }
    }
    state.view.col = col;
    setActiveLine(n, { force: true });
    codeScroll.focus({ preventScroll: true });
  });
  const onSelection = e => {
    if (state.view.mode !== 'code' || e.pointerType === 'touch') return;
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || !sel.rangeCount || !sel.anchorNode || !sel.focusNode) return;
    const range = sel.getRangeAt(0);
    /* anchorNode / focusNode 是 Selection 的属性（Range 上是 startContainer / endContainer） */
    const node = n => (n.nodeType === 1 ? n : n.parentElement);
    const a = node(sel.anchorNode), f = node(sel.focusNode);
    if (!a || !f || !a.closest('.line') || !f.closest('.line') || a.closest('.code-scroll') !== codeScroll || f.closest('.code-scroll') !== codeScroll) return;
    const text = sel.toString();
    if (!/[A-Za-z0-9_]/.test(text)) return;      // 只划选空白或标点：不打开
    const lines = selectionLines(range);
    if (!lines) return;
    openPopup({ line: lines[0], lineTo: lines[1], selText: text });
  };
  codeScroll.addEventListener('mouseup', onSelection);
  codeScroll.addEventListener('pointerup', e => { if (e.pointerType !== 'mouse') onSelection(e); });
  /* ---- 右栏 ---- */
  $('#tabs').addEventListener('click', e => { const b = e.target.closest('button'); if (b) showTab(b.dataset.t); });
  $('#p-race').addEventListener('click', e => {
    const ln = e.target.closest('[data-ln]');
    if (ln) { const go = () => jumpToLine(+ln.dataset.ln); if (ln.dataset.member && ln.dataset.member !== state.member) switchMember(ln.dataset.member).then(go); else go(); return; }
    const add = e.target.closest('[data-race-add]');
    if (add) {
      const race = state.unit.races[+add.dataset.raceAdd];
      const line = race[add.dataset.side][0];
      /* 已有与标签匹配的资源（按 validate._label_matches）时用它的 key，否则用标签 key */
      const target = resourcesForLabel(state.index, race.key)[0];
      openPopup({ line, key: target != null ? state.index.key[target] : race.key, why: 'race GT 的候选行' });
      return;
    }
    const cre = e.target.closest('[data-race-create]');
    if (cre) { const race = state.unit.races[+cre.dataset.raceCreate]; const line = race.A[0] || race.B[0]; openPopup({ line, key: race.key, why: 'race GT 引用的资源不存在' }); }
  });
  $('#p-todo').addEventListener('click', e => {
    /* 确认 / 撤销确认 / 全部确认 / 显示已确认 / 保存（都只改内存，保存由用户触发） */
    const cf = e.target.closest('[data-confirm]');
    if (cf) { const it = findTodoItem(cf.dataset.confirm); confirmIds(idsWithTwins(it || { id: cf.dataset.confirm }), `确认待确认条目 ${cf.dataset.confirm}`); return; }
    const uc = e.target.closest('[data-unconfirm]');
    if (uc) { const it = findTodoItem(uc.dataset.unconfirm); unconfirmIds(idsWithTwins(it || { id: uc.dataset.unconfirm }), `撤销确认 ${uc.dataset.unconfirm}`); return; }
    const ca = e.target.closest('[data-confirm-all]');
    if (ca) { const ids = pendingIdsOf(ca.dataset.confirmAll); confirmIds(ids, ca.dataset.confirmAll === 'all' ? '全部确认' : `全部确认（${GROUP_TITLES[ca.dataset.confirmAll] || ''}）`); return; }
    if (e.target.closest('[data-toggle-confirmed]')) { state.view.showConfirmed = !state.view.showConfirmed; renderTodo(); return; }
    if (e.target.closest('[data-todo-save]')) { save(); return; }
    if (e.target.closest('[data-todo-mark]')) { markReviewed(); return; }
    const gh = e.target.closest('[data-group]');
    if (gh) { const s = todoCollapsed; s.has(gh.dataset.group) ? s.delete(gh.dataset.group) : s.add(gh.dataset.group); renderTodo(); return; }
    const goLine = (ref, key) => {
      const [path, line] = splitLast(ref);
      const n = +line;
      const go = () => { jumpToLine(n); if (key) { state.view.focusKey = key; applyFocusClasses(); renderCards(); renderCodeHeader(); } };
      if (path && path !== state.member && state.unit.members.includes(path)) switchMember(path).then(go); else go();
    };
    const ue = e.target.closest('[data-use-edit]');
    if (ue) { const [path, line] = splitLast(ue.dataset.useEdit.slice(PATH_PREFIX.length)); const n = +line;
      const go = () => openPopup({ line: n, useRes: +ue.dataset.res });
      if (path !== state.member) switchMember(path).then(go); else go(); return; }
    const note = e.target.closest('[data-note]');
    if (note) { const [file, key, line] = splitAll(note.dataset.note); if (line) goLine(file + ':' + line, key); else { state.view.focusKey = key; applyFocusClasses(); renderCards(); renderCodeHeader(); } return; }
    const w = e.target.closest('[data-warn-ln]');
    if (w) { goLine(w.dataset.warnLn, w.dataset.warnKey); return; }
    const fl = e.target.closest('[data-flag-ln]');
    if (fl) { goLine(fl.dataset.flagLn, null); return; }
  });
  /* ---- JSON 编辑器 ---- */
  jsonText.addEventListener('input', validateJsonDebounced);
  jsonText.addEventListener('keydown', e => { if (e.key === 'Enter' && e.ctrlKey) { e.preventDefault(); applyJson(); } });
  $('#jsonApply').addEventListener('click', applyJson);
  $('#jsonDiscard').addEventListener('click', () => setMode('code'));
  window.addEventListener('beforeunload', e => { if (state.save.dirty) { e.preventDefault(); e.returnValue = ''; } });
  window.addEventListener('resize', () => requestAnimationFrame(updateWindow));
  document.addEventListener('keydown', onKeydown);
}
function splitAll(s) { const parts = s.split(':'); return [parts[0], parts[1], parts.slice(2).join(':')]; }
/* §5.12 快捷键总表 */
function onKeydown(e) {
  const mod = e.ctrlKey || e.metaKey;
  const k = e.key.toLowerCase();
  /* Ctrl+S：任何位置（含弹层、模态框、输入框）都拦截浏览器的「另存为」；模态框打开时只拦截不执行 */
  if (mod && k === 's') { e.preventDefault(); if (!state.modalOpen) save(); return; }
  /* Alt+J：JSON 模式下焦点在 textarea 里，所以要在 isTyping 之前处理（其他输入框内仍忽略） */
  if (e.altKey && k === 'j') {
    if (isTyping(e) && e.target !== jsonText) return;
    e.preventDefault();
    if (!state.modalOpen && !state.popup) setMode(state.view.mode === 'code' ? 'json' : 'code');
    return;
  }
  if (state.modalOpen) return;                       // 模态框自己处理 Enter / Esc
  if (state.popup) {
    if (e.key === 'Escape') { e.preventDefault(); closePopup(); return; }
    if (e.key === 'Enter' && !e.ctrlKey && !e.shiftKey && !e.altKey) { e.preventDefault(); acceptPopup(); return; }
    return;                                           // 其余按键（含 Tab）交给弹层
  }
  if (mod && e.key === 'Enter' && e.target === jsonText) { e.preventDefault(); applyJson(); return; }
  if (isTyping(e)) return;
  if (mod && k === 'm') { e.preventDefault(); markReviewed(); return; }
  if (mod && k === 'z') { e.preventDefault(); e.shiftKey ? redo() : undo(); return; }
  if (mod && k === 'y') { e.preventDefault(); redo(); return; }
  if (mod && k === 'g') { e.preventDefault(); $('#jump').focus(); $('#jump').select(); return; }
  if (mod || e.altKey) return;
  if (state.cardEdit && e.key === 'Escape') { cancelCardEdit(); return; }
  switch (e.key) {
    case '[': prevNext(-1); break;
    case ']': prevNext(1); break;
    case 'n': case 'N': nextUnreviewed(); break;
    case '/': e.preventDefault(); $('#q').focus(); $('#q').select(); break;
    case 'Escape':
      if (state.view.focusKey) { state.view.focusKey = null; applyFocusClasses(); renderCards(); renderCodeHeader(); }
      else if (document.activeElement === $('#q')) { $('#q').value = ''; state.list.search = ''; renderFileList(); $('#q').blur(); }
      else if (document.activeElement && document.activeElement.blur) document.activeElement.blur();
      break;
    case 'ArrowUp': case 'ArrowDown': case 'k': case 'K': case 'j': case 'J': case 'Enter': {
      if (document.activeElement !== codeScroll) return;
      e.preventDefault();
      if (e.key === 'Enter') { if (state.view.activeLine != null) openPopup({ line: state.view.activeLine }); }
      else moveActive(['ArrowUp', 'k', 'K'].includes(e.key) ? -1 : 1);
      break;
    }
  }
}
/* 启动 */
async function boot() {
  applyTheme();
  initSplitters();
  bindEvents();
  renderTopbar();
  await refreshUnits(false);
  pollJobs();
  const hash = new URLSearchParams(location.hash.replace(/^#/, ''));
  if (hash.get('theme') && THEME_TEXT[hash.get('theme')]) { store.set('sl.theme', hash.get('theme')); applyTheme(); renderTopbar(); }
  const path = hash.get('path') || store.get('sl.lastUnit', null) || (state.units[0] && state.units[0].json);
  if (path) await openUnit(path, { member: hash.get('member') || undefined });
  if (hash.get('tab')) showTab(hash.get('tab'));
  if (hash.get('demo') === 'json') setMode('json');
  if (hash.get('demo') === 'popup' && hash.get('line')) openPopup({ line: +hash.get('line'), selText: hash.get('sel') || '' });
  if (hash.get('demo') === 'select' && hash.get('line')) demoSelect(+hash.get('line'), +(hash.get('to') || hash.get('line')));
  if (hash.get('demo') === 'accept' && hash.get('line')) demoAccept(+hash.get('line'));
  const demos = (hash.get('demo') || '').split(',');   // demo 钩子可以用逗号组合（如 stale,markmenu）
  if (demos.includes('stale')) demoStale();                 // 测试钩子：把当前单元在内存里标成"审阅后有改动"
  if (demos.includes('markmenu')) { renderMarkMenu(); $('#markMenu').hidden = false; }
  if (hash.get('demo') === 'confirm') {   // 测试钩子：在内存里确认第一条待处理条目（不保存）
    const t = state.index.toConfirm;
    const it = [...t.aUses, ...t.notes, ...t.warnings, ...t.flags].find(x => !x.confirmed && x.id != null);
    if (it) confirmIds(idsWithTwins(it), '确认 ' + it.id);
  }
  if (hash.get('showconfirmed')) { state.view.showConfirmed = true; renderTodo(); }
  if (hash.get('focus') && state.index) { state.view.focusKey = hash.get('focus'); applyFocusClasses(); renderCards(); renderCodeHeader(); }
  if (hash.get('suite') && suitesOf().has(hash.get('suite'))) setSuiteScope(hash.get('suite'));   // 启动时限定「下一个未审阅」的套件范围
  if (hash.get('debug') && !/DEBUG/.test(document.title)) document.title = 'DEBUG ' + JSON.stringify({ dirty: state.save.dirty, pending: state.index ? state.index.toConfirm.pending : null, confirmed: state.data ? (state.data.confirmed || null) : null, popup: state.popup ? [state.popup.lineFrom, state.popup.lineTo] : null, review: state.unit ? (({ reviewed, flag, stale }) => ({ reviewed, flag, stale }))(reviewedState()) : null, next: nextUnreviewedTargets()[0] ? nextUnreviewedTargets()[0].json.split('/').pop() : null });
  setInterval(() => refreshUnits(true), 60000);
}
/* 测试钩子（#demo=select&line=A&to=B）：用真实布局在 A–B 行之间构造一个选区并派发 mouseup，
   验证划选 → 弹层（§5.1）的完整路径：Selection 的 anchor/focus、getClientRects 几何反查行号、候选生成 */
function demoSelect(from, to) {
  const sel = window.getSelection();
  const a = lineEls.get(from), b = lineEls.get(to);
  const info = { rendered: lineEls.size, hasA: !!a, hasB: !!b };
  try {
    if (!a || !b) { document.title = 'DEBUG ' + JSON.stringify(info); return; }
    const range = document.createRange();
    const ca = a.querySelector('.code'), cb = b.querySelector('.code');
    range.setStart(ca, 0);
    range.setEnd(cb, cb.childNodes.length);
    sel.removeAllRanges();
    sel.addRange(range);
    const sr = codeScroll.getBoundingClientRect();
    Object.assign(info, { ranges: sel.rangeCount, collapsed: sel.isCollapsed, text: sel.toString().slice(0, 40), rects: range.getClientRects().length, srTop: sr.top, srBottom: sr.bottom, firstRect: (() => { const r = range.getClientRects()[0]; return r && [r.top, r.bottom]; })(), scrollable: codeScroll.scrollHeight > codeScroll.clientHeight });
    codeScroll.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, clientX: 400, clientY: 300 }));
    info.popup = state.popup ? [state.popup.lineFrom, state.popup.lineTo] : null;
  } catch (e) { info.err = String(e && e.stack || e); }
  document.title = 'DEBUG ' + JSON.stringify(info);
}
/* 测试钩子（#demo=stale）：不经过 git，把当前单元的审阅状态在内存里改成"审阅之后有改动"，用于检查列表行、进度、按钮与菜单 */
function demoStale() {
  if (!state.unit) return;
  const at = new Date(Date.now() - 3600 * 1000).toISOString();
  const u = currentUnitSummary();
  if (u) { u.reviewed = false; u.reviewed_stale = true; u.changed_at = at; }
  if (state.unit.dir_unit) {
    const ms = {}; state.unit.members.forEach(m => { ms[m] = { reviewed: false, stale: state.data.reviewed_members && !!state.data.reviewed_members[m], changed_at: state.data.reviewed_members && state.data.reviewed_members[m] ? at : null }; });
    state.unit.review_state = { reviewed: false, flag: !!state.data.reviewed, stale: true, changed_at: null, uncommitted: false, members: ms };
  } else state.unit.review_state = { reviewed: false, flag: !!state.data.reviewed, stale: !!state.data.reviewed, changed_at: state.data.reviewed ? at : null, uncommitted: false };
  renderAll(); renderFileList();
}
/* 测试钩子（#demo=accept&line=N）：先滚动，再在第 N 行打开弹层并接受（只改内存，不保存），
   把接受前后的 scrollTop 写进 document.title，用于验证编辑后代码区不会跳回顶部 */
function demoAccept(n) {
  codeScroll.scrollTop = Math.max(0, (n - 8) * ROW_H);
  updateWindow();
  const before = codeScroll.scrollTop, sl = codeScroll.scrollLeft;
  openPopup({ line: n });
  acceptPopup();
  document.title = `DEBUG accept scrollTop before ${before} after ${codeScroll.scrollTop} scrollLeft ${sl}/${codeScroll.scrollLeft} undo ${state.undo.length}`;
}
boot();

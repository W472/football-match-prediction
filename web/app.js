/* =====================================================================
   Football Analytics Console
   纯原生 JS，无构建步骤。所有计算来自本地 Python 后端。
   ===================================================================== */
(() => {
  'use strict';

  // ---------------------------------------------------------------- 工具
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));

  const pct = (x, d = 1) => (x == null || !isFinite(x) ? '—' : (x * 100).toFixed(d) + '%');
  const odd = (x) => (x == null || !isFinite(x) ? '—' : Number(x).toFixed(2));
  const num = (x, d = 2) => (x == null || !isFinite(x) ? '—' : Number(x).toFixed(d));
  const signed = (x, d = 2) => (x == null ? '—' : (x >= 0 ? '+' : '') + Number(x).toFixed(d));
  const fmtLine = (v) => (v === 0 ? '0' : (v > 0 ? '+' : '') + String(Number(Number(v).toFixed(2))));
  const crest = (name) => String(name || '?').replace(/[^\u4e00-\u9fa5A-Za-z0-9]/g, '').slice(0, 2).toUpperCase() || '?';

  const MANUAL_KEY = '_manual_';
  const LS_MATCHES = 'football.manualMatches.v1';
  const LS_MATCHES_BAK = 'football.manualMatches.bak';   // 清空前留的底，误清可恢复
  const AI_LS_KEY = 'footdad.ai.history.v1';            // AI 助手对话历史（仅存浏览器本地）

  // 赛前修正预设：勾选后乘到对应系数上（缺阵越多折扣越大）
  // 动机类预设（保级生死战 / 杯赛两回合）按实证方向给温和幅度：双回合首回合均进球
  // 低于预期、次回合高于预期（1 球分差时落后方场均 1.7 球），保级队主场略好于模型预期；
  // 样本不足百场、不显著，所以不进模型，由人工判断后勾选折算
  // 红牌预设（少打一人）取自 2026-27 五联赛红牌场次边际效应：被罚下一方场均进球
  // ×0.67、失球 ×1.40（整场平均口径）；比赛内事件无法赛前预测，只供出现红牌后粗估
  const ADJ_PRESETS = [
    { id: 'fw', label: '核心前锋缺阵', att: 0.86, def: 1.00 },
    { id: 'mf', label: '主力中场缺阵', att: 0.93, def: 1.03 },
    { id: 'df', label: '核心后卫缺阵', att: 1.00, def: 1.12 },
    { id: 'gk', label: '主力门将缺阵', att: 1.00, def: 1.08 },
    { id: 'rot', label: '轮换 / 体能', att: 0.95, def: 1.05 },
    { id: 'bad', label: '近期状态差', att: 0.93, def: 1.06 },
    { id: 'hot', label: '状态火热', att: 1.06, def: 0.97 },
    { id: 'must', label: '关键战动力足', att: 1.04, def: 0.99 },
    { id: 'releg', label: '保级生死战', att: 1.05, def: 0.98 },
    { id: 'cup1', label: '杯赛首回合', att: 0.93, def: 0.95 },
    { id: 'cupchase', label: '次回合落后搏命', att: 1.09, def: 1.04 },
    { id: 'cuphold', label: '次回合领先守成', att: 0.94, def: 0.96 },
    { id: 'travel', label: '长途奔波', att: 0.97, def: 1.03 },
    { id: 'red', label: '少打一人（红牌）', att: 0.67, def: 1.40 },
  ];

  // ---------------------------------------------------------------- 状态
  const state = {
    datasets: [],
    params: {},
    result: null,
    teams: [],
    prob: Object.create(null),
    odds: Object.create(null),
    payoutRate: 70,         // 竞彩返还率 %：折算其它玩法表的“竞彩参考赔率”（默认七成，可在胜平负卡片里改）
    adj: {
      home: { picks: {}, att: 1, def: 1 },
      away: { picks: {}, att: 1, def: 1 },
    },
    matches: [],
    editing: null,
    rankSort: { key: 'refOverall', desc: true },
    rankQuery: '',
    rankLeague: '',
    standings: null,        // 联赛积分榜：/api/standings 的结果
    standingsLeague: '',    // 当前选中的联赛
    stSort: 'pts',          // 积分榜排序口径：pts 积分 / ppg 场均
    cmp: { a: '', b: '', result: null, busy: false },   // 球队对比
    leagues: null,          // 联赛配置编辑副本 {leagues:{名:强度}, teams:{队:联赛}}
    leagueDefaults: {},
    leagueGuess: {},
    lgQuery: '',
    lgFilter: '',
    leagueFitNote: '',       // 上次「按数据校准」的结果说明
    leagueAuto: (() => {
      // 分析时按数据动态校准联赛强度（默认开，记住上次选择）
      try { return localStorage.getItem('footdad.leagueAuto') !== '0'; } catch (e) { return true; }
    })(),
    hintHidden: Object.create(null),
    leagueAvg: 2.7,
    busy: false,
    pending: false,
    analyzeAbort: null,     // 当前分析请求的取消器：切对阵/改参数时中止旧请求
    tab: 'home',
    dataHtml: null,
    dataKey: null,
    intel: null,            // 赛前情报：{key, phase: 'loading'|'done'|'error', data, error}
    intelApplied: null,     // 已应用的情报快照：{key, lineupType, home, away, suggest}（检测临场变化）
    intelAutoKey: '',       // 已自动预取过的对阵 key（避免反复自动请求）
    intelAbort: null,       // 当前赛前情报请求的取消器
    experts: null,          // 市场专家明细：/api/experts 的状态（LogLoss / 启用桶数）
    homeFx: null,           // 未来两日对阵：/api/fixtures 的结果
    homeFxPhase: '',        // '' | 'loading' | 'error'
    homeFxError: '',
    homeHeroBound: { h: '', a: '' },   // 首页 hero 输入框上次绑定的队名（用于判断用户是否正在编辑）
    fxEdit: '',             // 正在录比分的对阵 id（'' = 没有在编辑）
    homeSt: null,           // 首页积分榜预览：/api/standings
    homeStPhase: '',        // '' | 'loading'（避免重复请求）
    homeStError: '',        // 首页积分榜读取失败原因（展示给用户，不静默吞掉）
    homeStLeague: '',       // 预览选中的联赛
    logos: {},              // 队徽：中文队名 → FotMob id（/api/logos）
    players: null,          // 球员榜：{data, status}
    playersPhase: '',       // '' | 'loading' | 'error'
    playersError: '',
    playersLeague: '',      // 球员榜选中的联赛
    playersStat: 'goals',   // 球员榜选中的榜单
    plPoll: null,           // 球员数据抓取中的轮询定时器
    plPollStart: 0,         // 轮询开始时间（限定最长轮询时长，避免无限轮询）
    ai: {                   // AI 助手：大模型 + Agent 工具循环
      messages: loadAiHistory(),
      busy: false,
      config: null,
      configOpen: false,
      formLoaded: false,
      live: null,           // 正在进行的这一轮：{phase, step, maxSteps, trace}
      abort: null,
      traceOpen: Object.create(null),
      images: [],           // 待发送的多模态图片：[{id, name, bytes, dataUrl}]
    },
    kb: {                  // 知识库 / RAG 管理
      status: null,
      docs: [],
      stack: null,
      loaded: false,
      loading: false,
      results: null,
      searchQ: '',
      editingId: '',
      readonly: false,
    },
    aiStack: {             // AI 能力栈：提示词模板 / 术语库 / LangChain / 多模态
      stack: null,
      loaded: false,
      loading: false,
      prompts: { q: '', category: '', items: [], categories: [], stats: null, activeId: '' },
      promptVars: {},      // 当前模板的变量草稿
      promptRendered: null,// POST /api/ai/prompts/preview 结果
      glossary: { q: '', category: '', items: [], categories: [], stats: null, activeTerm: '' },
      glossaryDetail: null,
      ragQ: '',
      ragResult: null,
      ragBusy: false,
    },
  };

  // ---------------------------------------------------------------- 队徽
  // 有 FotMob id → 官方队徽图；没有或图片加载失败 → 队名缩写圆形徽章兜底
  function tbadge(name, cls) {
    const id = (state.logos || {})[name];
    const chip = esc(crest(name));
    const c = cls ? ' ' + cls : '';
    if (!id) {
      return '<span class="tbadge is-fallback' + c + '" title="' + esc(name) +
        '"><i>' + chip + '</i></span>';
    }
    return '<span class="tbadge' + c + '" title="' + esc(name) + '">' +
      '<img src="https://images.fotmob.com/image_resources/logo/teamlogo/' + esc(id) +
      '.png" alt="" loading="lazy" referrerpolicy="no-referrer" ' +
      'onerror="this.style.display=\'none\';this.parentNode.classList.add(\'is-fallback\')">' +
      '<i>' + chip + '</i></span>';
  }

  // ---------------------------------------------------------------- 手动录入对阵
  // 半场比分统一存 "1-0" 字符串：空、格式不对、大于全场都当没填
  function cleanHt(ht, hg, ag) {
    let h = null;
    let a = null;
    if (Array.isArray(ht) && ht.length === 2) {
      h = parseInt(ht[0], 10);
      a = parseInt(ht[1], 10);
    } else if (ht != null && String(ht).trim() !== '') {
      const mm = String(ht).trim().match(/^(\d{1,2})\s*[-:：]\s*(\d{1,2})$/);
      if (mm) { h = parseInt(mm[1], 10); a = parseInt(mm[2], 10); }
    }
    if (h == null || a == null || !(h >= 0 && h <= 30) || !(a >= 0 && a <= 30)) return '';
    if (hg != null && (h > hg || a > ag)) return '';
    return h + '-' + a;
  }

  function matchFromRaw(m) {
    const hg = parseInt(m.hg, 10) || 0;
    const ag = parseInt(m.ag, 10) || 0;
    return {
      date: String(m.date || ''), home: String(m.home), away: String(m.away),
      hg: hg, ag: ag, ht: cleanHt(m.ht, hg, ag),
    };
  }

  function loadManual() {
    try {
      const raw = localStorage.getItem(LS_MATCHES);
      const arr = raw ? JSON.parse(raw) : [];
      state.matches = Array.isArray(arr)
        ? arr.filter((m) => m && m.home && m.away && m.hg != null && m.ag != null)
          .map(matchFromRaw)
        : [];
    } catch (e) {
      state.matches = [];
    }
  }

  function saveManual() {
    try {
      const prev = localStorage.getItem(LS_MATCHES);
      if (prev && !state.matches.length && prev !== '[]') {
        localStorage.setItem(LS_MATCHES_BAK, prev);   // 清空前留一份
      } else if (state.matches.length) {
        localStorage.removeItem(LS_MATCHES_BAK);      // 列表非空时备份已没必要
      }
      localStorage.setItem(LS_MATCHES, JSON.stringify(state.matches));
    } catch (e) { /* 忽略 */ }
  }

  function loadManualBackup() {
    try {
      const raw = localStorage.getItem(LS_MATCHES_BAK);
      const arr = raw ? JSON.parse(raw) : [];
      return Array.isArray(arr)
        ? arr.filter((m) => m && m.home && m.away && m.hg != null && m.ag != null)
          .map(matchFromRaw)
        : [];
    } catch (e) {
      return [];
    }
  }

  function restoreManualBackup() {
    const bak = loadManualBackup();
    if (!bak.length) { toast('没有可恢复的备份', true); return; }
    state.matches = bak;
    saveManual();
    renderManual();
    paintDatasetMeta(state.params.dataFile);
    toast('已恢复 ' + bak.length + ' 场录入');
    schedule(60);
    if (state.tab === 'data') renderData(true);
  }

  const todayISO = () => {
    const d = new Date();
    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') +
      '-' + String(d.getDate()).padStart(2, '0');
  };

  function normDate(tok) {
    const m = String(tok).replace(/[./]/g, '-').match(/^(\d{4})-(\d{1,2})-(\d{1,2})$/);
    if (!m) return null;
    const mm = parseInt(m[2], 10);
    const dd = parseInt(m[3], 10);
    if (mm < 1 || mm > 12 || dd < 1 || dd > 31) return null;
    return m[1] + '-' + String(mm).padStart(2, '0') + '-' + String(dd).padStart(2, '0');
  }

  // 一行一场：日期可省（沿用上一行），比分可写 3-1 / 3:1 / 「2 1」两个独立数字，
  // 半场比分可选：半1-0 / 半场1-0 / 上半场1-0 / HT1-0 / (1-0)
  function parseMatchLine(line, fallback) {
    const tokens = String(line).replace(/[,，;；|\t]+/g, ' ').trim().split(/\s+/).filter(Boolean);
    if (tokens.length < 3) return null;

    let date = fallback;
    const d0 = normDate(tokens[0]);
    if (d0) { date = d0; tokens.shift(); }
    if (tokens.length < 3) return null;

    let ht = '';
    for (let i = 0; i < tokens.length; i++) {
      const mm = /^(?:半场|上半场|半|ht)[:=：]?(\d{1,2})[-:：](\d{1,2})$/i.exec(tokens[i]) ||
        /^[(（](\d{1,2})[-:：](\d{1,2})[)）]$/.exec(tokens[i]);
      if (!mm) continue;
      ht = parseInt(mm[1], 10) + '-' + parseInt(mm[2], 10);
      tokens.splice(i, 1);
      break;
    }

    let hg = null;
    let ag = null;
    let home = '';
    let away = '';

    const si = tokens.findIndex((t) => /^\d{1,2}[-:：]\d{1,2}$/.test(t));
    if (si >= 0) {
      const mm = tokens[si].split(/[-:：]/);
      hg = parseInt(mm[0], 10);
      ag = parseInt(mm[1], 10);
      const rest = tokens.slice(0, si).concat(tokens.slice(si + 1));
      if (rest.length < 2) return null;
      home = rest[0];
      away = rest.length === 2 ? rest[1] : rest[rest.length - 1];
    } else {
      // 两个连续纯数字当比分，前后分别是主客队
      const isNum = (t) => /^\d{1,2}$/.test(t);
      let p = -1;
      for (let i = 1; i + 2 <= tokens.length - 1; i++) {
        if (isNum(tokens[i]) && isNum(tokens[i + 1])) { p = i; break; }
      }
      if (p < 0) return null;
      hg = parseInt(tokens[p], 10);
      ag = parseInt(tokens[p + 1], 10);
      home = tokens.slice(0, p).join(' ');
      away = tokens.slice(p + 2).join(' ');
    }

    if (hg == null || ag == null || hg > 30 || ag > 30) return null;
    if (!home || !away || home === away) return null;
    return { date: date, home: home, away: away, hg: hg, ag: ag, ht: cleanHt(ht, hg, ag) };
  }

  function parseManualText(text) {
    const rows = [];
    const bad = [];
    let last = todayISO();
    String(text).split(/\r?\n/).forEach((line) => {
      const s = line.trim();
      if (!s || s.charAt(0) === '#') return;
      const r = parseMatchLine(s, last);
      if (!r) { bad.push(s); return; }
      last = r.date;
      rows.push(r);
    });
    return { rows: rows, bad: bad };
  }

  function manualTeamCount() {
    const set = Object.create(null);
    state.matches.forEach((m) => { set[m.home] = 1; set[m.away] = 1; });
    return Object.keys(set).length;
  }

  function renderTeamOptions() {
    const set = new Set(state.teams || []);
    state.matches.forEach((m) => { set.add(m.home); set.add(m.away); });
    const dl = $('#teamOptions');
    if (dl) {
      dl.innerHTML = Array.from(set).sort().map((t) =>
        '<option value="' + esc(t) + '"></option>').join('');
    }
  }

  function manualRow(m, i) {
    if (state.editing === i) {
      const htp = String(m.ht || '').split('-');
      const hth = htp.length === 2 ? htp[0] : '';
      const hta = htp.length === 2 ? htp[1] : '';
      return '<div class="manual-item editing">' +
        '<div class="mi-line">' +
          '<input class="mi-date" value="' + esc(m.date) + '" placeholder="YYYY-MM-DD" maxlength="10">' +
          '<input class="mi-hg" type="number" min="0" max="30" value="' + m.hg + '">' +
          '<span class="mi-sep">:</span>' +
          '<input class="mi-ag" type="number" min="0" max="30" value="' + m.ag + '">' +
        '</div>' +
        '<div class="mi-line">' +
          '<input class="mi-home" list="teamOptions" value="' + esc(m.home) + '" maxlength="24" placeholder="主队">' +
          '<span class="mi-vs">vs</span>' +
          '<input class="mi-away" list="teamOptions" value="' + esc(m.away) + '" maxlength="24" placeholder="客队">' +
        '</div>' +
        '<div class="mi-line">' +
          '<span class="mi-ht-label">半场</span>' +
          '<input class="mi-hth" type="number" min="0" max="30" value="' + hth + '" placeholder="—">' +
          '<span class="mi-sep">:</span>' +
          '<input class="mi-hta" type="number" min="0" max="30" value="' + hta + '" placeholder="—">' +
          '<span class="mi-ht-tip">可选 · 填了用于校准半场模型</span>' +
        '</div>' +
        '<div class="mi-actions">' +
          '<button class="mi-save" data-i="' + i + '">保存</button>' +
          '<button class="mi-cancel" data-i="' + i + '">取消</button>' +
        '</div>' +
      '</div>';
    }
    return '<div class="manual-item">' +
      '<span class="d" title="' + esc(m.date) + '">' + esc(String(m.date).slice(5)) + '</span>' +
      '<span class="m"><b>' + esc(m.home) + '</b> <span class="s">' + m.hg + '-' + m.ag + '</span> ' +
        esc(m.away) + (m.ht ? ' <span class="ht" title="半场比分">半 ' + esc(m.ht) + '</span>' : '') +
      '</span>' +
      '<button class="edit" data-i="' + i + '" title="编辑这场">✎</button>' +
      '<button class="del" data-i="' + i + '" title="删除这场">×</button>' +
    '</div>';
  }

  function renderManual() {
    const el = $('#manualList');
    if (!el) return;
    const n = state.matches.length;
    if (state.editing != null && (state.editing < 0 || state.editing >= n)) state.editing = null;
    const hint = $('#manualHint');
    if (hint) hint.textContent = n ? n + ' 场 / ' + manualTeamCount() + ' 队' : '还没录入';
    const note = $('#manualNote');
    if (note) {
      note.textContent = n >= 10
        ? '已录入 ' + n + ' 场，可直接建模 · 点 ✎ 修改 · 只存浏览器本地'
        : '还差 ' + (10 - n) + ' 场才能建模 · 点 ✎ 修改 · 只存浏览器本地';
    }
    renderTeamOptions();
    if (!n) {
      const bak = loadManualBackup();
      el.innerHTML = '<span class="hint">例如：2026-03-01 曼城 3-1 阿森纳</span>' +
        (bak.length ? '<button class="btn ghost mini manual-restore" type="button">' +
          '恢复上次清空的 ' + bak.length + ' 场</button>' : '');
      return;
    }
    el.innerHTML = state.matches.map(manualRow).join('');
    if (state.editing != null) {
      const box = el.querySelector('.manual-item.editing');
      const input = box && box.querySelector('.mi-home');
      if (input) input.focus();
    }
  }

  function saveManualEdit(i, box) {
    const m = state.matches[i];
    if (!m || !box) return;
    const date = normDate(box.querySelector('.mi-date').value) || m.date;
    const home = box.querySelector('.mi-home').value.trim();
    const away = box.querySelector('.mi-away').value.trim();
    const hg = parseInt(box.querySelector('.mi-hg').value, 10);
    const ag = parseInt(box.querySelector('.mi-ag').value, 10);
    const hth = box.querySelector('.mi-hth').value.trim();
    const hta = box.querySelector('.mi-hta').value.trim();
    if (!home || !away) { toast('主队和客队都要填', true); return; }
    if (home === away) { toast('主队和客队不能是同一支球队', true); return; }
    if (!(hg >= 0 && hg <= 30) || !(ag >= 0 && ag <= 30)) {
      toast('比分要在 0~30 之间', true);
      return;
    }
    let ht = '';
    if (hth !== '' || hta !== '') {
      const a = parseInt(hth, 10);
      const b = parseInt(hta, 10);
      if (!(a >= 0 && a <= 30) || !(b >= 0 && b <= 30)) {
        toast('半场比分两个数字都要填，0~30 之间', true);
        return;
      }
      if (a > hg || b > ag) { toast('半场比分不能大于全场比分', true); return; }
      ht = a + '-' + b;
    }
    state.matches[i] = { date: date, home: home, away: away, hg: hg, ag: ag, ht: ht };
    state.editing = null;
    saveManual();
    renderManual();
    paintDatasetMeta(state.params.dataFile);
    toast('已更新：' + home + ' ' + hg + '-' + ag + ' ' + away);
    schedule(60);
    if (state.tab === 'data') renderData(true);
  }

  async function saveManualFile() {
    if (!state.matches.length) { toast('还没录入的比赛', true); return; }
    try {
      const r = await api('/api/manual/save', { matches: state.matches });
      const boot2 = await api('/api/bootstrap');
      state.datasets = boot2.datasets || [];
      fillDatasetSelect();
      toast('已存成 ' + r.dataset.file + '（' + r.dataset.imported + ' 场），下拉框里可直接复用');
    } catch (e) {
      toast('存盘失败：' + e.message, true);
    }
  }

  // 把当前数据源（左上选中的 CSV）的全部比赛载入录入列表
  async function importDatasetMatches() {
    const file = state.params.dataFile;
    if (!file || file === MANUAL_KEY) {
      toast('先在左上「数据源」里选一个 CSV，再点这里载入', true);
      return;
    }
    const cur = state.datasets.find((d) => d.file === file);
    const name = cur ? cur.name : file;
    const total = cur ? cur.matches : '全部';
    const tip = state.matches.length
      ? '把「' + name + '」（' + total + ' 场）载入录入列表？\n当前列表的 ' + state.matches.length + ' 场会被替换。'
      : '把「' + name + '」（' + total + ' 场）载入录入列表？';
    if (!confirm(tip)) return;
    try {
      const r = await api('/api/preview?file=' + encodeURIComponent(file) + '&limit=0');
      const rows = (r.rows || [])
        .map(matchFromRaw)
        .filter((m) => m.home && m.away)
        .sort((a, b) => String(a.date).localeCompare(String(b.date)));
      if (!rows.length) { toast('这个数据源里没有读到比赛', true); return; }
      state.matches = rows;
      state.editing = null;
      saveManual();
      renderManual();
      state.params.dataFile = MANUAL_KEY;
      $('#datasetSelect').value = MANUAL_KEY;
      paintDatasetMeta(MANUAL_KEY);
      toast('已载入 ' + rows.length + ' 场到录入列表，已切到手动录入模式');
      schedule(60);
      if (state.tab === 'data') renderData(true);
    } catch (e) {
      toast('载入失败：' + e.message, true);
    }
  }

  function addManualMatches() {
    const box = $('#manualInput');
    const res = parseManualText(box.value);
    if (!res.rows.length) {
      toast(res.bad.length ? ('没能识别：' + res.bad[0]) : '先输入比赛，每行一场', true);
      return;
    }
    const seen = Object.create(null);
    state.matches.forEach((m) => { seen[m.date + '|' + m.home + '|' + m.away] = 1; });
    const add = [];
    let dup = 0;
    res.rows.forEach((r) => {
      const k = r.date + '|' + r.home + '|' + r.away;
      if (seen[k]) { dup += 1; return; }
      seen[k] = 1;
      add.push(r);
    });
    if (!add.length) {
      toast('这几场已经录过了', true);
      return;
    }

    state.matches = state.matches.concat(add);
    saveManual();
    renderManual();
    box.value = '';

    if (state.params.dataFile !== MANUAL_KEY) {
      state.params.dataFile = MANUAL_KEY;
      $('#datasetSelect').value = MANUAL_KEY;
    }
    paintDatasetMeta(MANUAL_KEY);

    const bits = ['已加入 ' + add.length + ' 场'];
    if (dup) bits.push(dup + ' 场重复已跳过');
    if (res.bad.length) bits.push(res.bad.length + ' 行没识别');
    toast(bits.join('，'));
    schedule(60);
    if (state.tab === 'data') renderData(true);
  }

  // ---------------------------------------------------------------- 请求
  // 统一超时与错误提示：任何请求不会无限挂起；超时 / 断网都给出可读中文消息。
  // opts: { timeout: 毫秒, signal: 外部 AbortSignal }
  async function api(url, body, opts) {
    opts = opts || {};
    const timeout = opts.timeout != null ? opts.timeout : 20000;
    const ac = new AbortController();
    let timedOut = false;
    const timer = setTimeout(() => { timedOut = true; ac.abort(); }, Math.max(1000, timeout));
    const outer = opts.signal || null;
    const onOuter = () => ac.abort();
    if (outer) {
      if (outer.aborted) ac.abort();
      else outer.addEventListener('abort', onOuter, { once: true });
    }
    const path = String(url).split('?')[0];
    const opt = { method: body === undefined ? 'GET' : 'POST', signal: ac.signal };
    if (body !== undefined) {
      opt.headers = { 'Content-Type': 'application/json' };
      opt.body = JSON.stringify(body);
    }
    try {
      const res = await fetch(url, opt);
      const text = await res.text();
      let data = {};
      if (text) {
        try { data = JSON.parse(text); }
        catch (e) {
          if (res.ok) throw new Error('后端返回了无法解析的内容：' + path);
          data = {};
        }
      }
      if (!res.ok) throw new Error((data && data.error) || ('请求失败 (' + res.status + ')'));
      return data;
    } catch (e) {
      if (e && e.name === 'AbortError') {
        if (timedOut) {
          const err = new Error('请求超时（超过 ' + Math.round(timeout / 1000) +
            ' 秒无响应）：' + path + '，请检查后端状态或稍后重试');
          err.name = 'TimeoutError';
          throw err;
        }
        const err = new Error('请求已取消');
        err.name = 'AbortError';
        throw err;
      }
      if (e && e.name === 'TypeError') {
        throw new Error('无法连接本地服务（可能后端未启动或已断开）：' + path);
      }
      throw e;
    } finally {
      clearTimeout(timer);
      if (outer) outer.removeEventListener('abort', onOuter);
    }
  }

  // ---------------------------------------------------------------- 界面状态
  function setStatus(text, kind) {
    const el = $('#status');
    el.className = 'status' + (kind ? ' is-' + kind : '');
    el.innerHTML = '<i class="dot"></i><span>' + esc(text) + '</span>';
  }

  let toastTimer = null;
  function toast(msg, isErr) {
    const el = $('#toast');
    el.textContent = msg;
    el.className = 'toast show' + (isErr ? ' err' : '');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.className = 'toast'; }, 2800);
  }

  function setBusy(on) {
    const btn = $('#runBtn');
    btn.disabled = on;
    btn.classList.toggle('is-loading', on);
    $('.run-text').textContent = on ? '计算中…' : '运行分析';
  }

  // ---------------------------------------------------------------- 启动
  async function boot() {
    setStatus('连接后端…', 'busy');
    try {
      const b = await api('/api/bootstrap');
      state.datasets = b.datasets || [];
      const d = b.defaults || {};
      state.params = {
        dataFile: d.dataFile || '',
        home: d.home || '',
        away: d.away || '',
        neutral: !!d.neutral,
        halfLife: d.halfLife != null ? d.halfLife : 120,
        ridge: d.ridge != null ? d.ridge : 0.16,
        matchLeague: '',
      };
      // 滑块偏好的本地保存：刷新后沿用上次手动设置（自动调参也会写入）
      try {
        const hl = parseInt(localStorage.getItem('footdad.halfLife'), 10);
        if (hl >= 30 && hl <= 3000) state.params.halfLife = hl;
        const rg = parseFloat(localStorage.getItem('footdad.ridge'));
        if (rg >= 0 && rg <= 1) state.params.ridge = rg;
        const pr = parseFloat(localStorage.getItem('footdad.payoutRate'));
        if (pr >= 10 && pr <= 100) state.payoutRate = pr;
      } catch (err) { /* 忽略 */ }
      fillDatasetSelect();
      paintDatasetMeta(state.params.dataFile);
      applyControls();
      if (!state.datasets.length) {
        $('#view-analysis').innerHTML = '<div class="error-box">数据库还是空的。' +
          '先在左侧「添加球队」里录入比赛，或导入比分 CSV。</div>';
        setStatus('数据库为空', 'err');
        switchTab('home');
        return;
      }
      // 首屏先渲染首页，不等模型拟合；队徽/分析在后台加载，完成后原地更新
      switchTab('home');
      loadLogos();
      runAnalysis();
    } catch (e) {
      const msg = '无法连接后端服务：' + ((e && e.message) || '网络错误') +
        '\n\n请确认已运行：python web_server.py';
      const an = $('#view-analysis');
      if (an) an.innerHTML = '<div class="error-box">' + esc(msg) + '</div>';
      const home = $('#view-home');
      if (home) {
        home.innerHTML = '<div class="error-box">' + esc(msg) +
          '<div style="margin-top:12px"><button class="btn" type="button" data-act="boot-retry">重新连接</button></div></div>';
      }
      setStatus('后端未连接', 'err');
    }
  }

  // 队徽异步加载：不阻塞首屏；拿到后原地替换已渲染的兜底徽章
  let logosReq = null;
  function applyLogos() {
    $$('.tbadge.is-fallback').forEach((el) => {
      const name = el.getAttribute('title') || '';
      const id = (state.logos || {})[name];
      if (!id) return;
      el.classList.remove('is-fallback');
      el.innerHTML = '<img src="https://images.fotmob.com/image_resources/logo/teamlogo/' +
        esc(id) + '.png" alt="" loading="lazy" referrerpolicy="no-referrer" ' +
        'onerror="this.style.display=\'none\';this.parentNode.classList.add(\'is-fallback\')">' +
        '<i>' + esc(crest(name)) + '</i>';
    });
  }
  async function loadLogos() {
    if (logosReq) return logosReq;
    logosReq = api('/api/logos', undefined, { timeout: 15000 }).then((r) => {
      state.logos = (r && r.logos) || {};
      applyLogos();
    }).catch(() => { /* 队徽加载失败不影响主流程 */ }).finally(() => { logosReq = null; });
    return logosReq;
  }

  function fillDatasetSelect() {
    const sel = $('#datasetSelect');
    sel.innerHTML = state.datasets.map((d) =>
      '<option value="' + esc(d.file) + '">' + esc(d.name) + '（' + d.matches + ' 场）</option>'
    ).join('');
    if (!state.datasets.some((d) => d.file === state.params.dataFile)) {
      state.params.dataFile = state.datasets.length ? state.datasets[0].file : '';
    }
    sel.value = state.params.dataFile;
    // 先用数据集自带名单垫底，第一次分析回来前搜索也能用
    const cur = state.datasets.find((d) => d.file === state.params.dataFile);
    if (cur && Array.isArray(cur.teamList)) {
      state.teams = cur.teamList.slice();
      renderTeamOptions();
    }
    paintDatasetMeta(state.params.dataFile);
  }

  function paintDatasetMeta(file) {
    if (file === MANUAL_KEY) {
      const n = state.matches.length;
      if (!n) {
        $('#dataHint').textContent = '手动录入';
        $('#datasetMeta').innerHTML = '在下方「录入对阵」里自己填比赛，不写文件、不上传。至少 10 场。';
        return;
      }
      const days = state.matches.map((m) => m.date).sort();
      $('#dataHint').textContent = n + ' 场 / ' + manualTeamCount() + ' 队';
      const htN = state.matches.filter((m) => m.ht).length;
      $('#datasetMeta').innerHTML = '<b>' + n + '</b> 场录入 · <b>' + manualTeamCount() +
        '</b> 支球队<br>' + (days[0] || '—') + ' → ' + (days[days.length - 1] || '—') +
        '<br>' + (htN ? '带半场比分 <b>' + htN + '</b> 场（用于校准半场模型）'
          : '半场比分可选，填了能校准半场模型');
      return;
    }
    const cur = state.datasets.find((d) => d.file === file);
    if (!cur) {
      $('#dataHint').textContent = '—';
      $('#datasetMeta').textContent = '—';
      return;
    }
    $('#dataHint').textContent = cur.matches + ' 场 / ' + cur.teams + ' 队';
    $('#datasetMeta').innerHTML = '<b>' + cur.matches + '</b> 场比赛 · <b>' + cur.teams +
      '</b> 支球队<br>' + cur.from + ' → ' + cur.to;
  }

  // 数据文件被改写（改比赛/合并队名）后刷新数据集下拉
  async function refreshDatasets() {
    try {
      const b = await api('/api/bootstrap');
      state.datasets = b.datasets || [];
      fillDatasetSelect();
    } catch (e) {
      toast('刷新数据集列表失败：' + e.message, true);
    }
  }

  // ---------------------------------------------------------------- 赛前修正
  function adjSide(side) { return side === 'home' ? state.adj.home : state.adj.away; }

  // 预设乘积 × 滑块 = 最终系数；att 只缩放本队进球，def 只缩放本队失球
  function adjFactors(side) {
    const a = adjSide(side);
    let att = 1;
    let def = 1;
    ADJ_PRESETS.forEach((p) => {
      if (!a.picks[p.id]) return;
      att *= p.att;
      def *= p.def;
    });
    return { att: att * a.att, def: def * a.def };
  }

  function renderAdj() {
    ['home', 'away'].forEach((side) => {
      const a = adjSide(side);
      const cap = side === 'home' ? 'Home' : 'Away';
      const team = state.params[side];
      const name = $('#adj' + cap + 'Name');
      if (name) name.textContent = (side === 'home' ? '主队' : '客队') + (team ? ' · ' + team : '');
      const presets = $('#adj' + cap + 'Presets');
      if (presets) {
        presets.innerHTML = ADJ_PRESETS.map((p) =>
          '<button class="adj-preset' + (a.picks[p.id] ? ' is-on' : '') + '" type="button" ' +
          'data-side="' + side + '" data-id="' + p.id + '" ' +
          'title="进球 ×' + p.att.toFixed(2) + ' · 失球 ×' + p.def.toFixed(2) + '">' +
          p.label + '</button>').join('');
      }
      const sAtt = $('#' + side + 'Att');
      const sDef = $('#' + side + 'Def');
      if (sAtt) sAtt.value = a.att;
      if (sDef) sDef.value = a.def;
      const oAtt = $('#' + side + 'AttOut');
      const oDef = $('#' + side + 'DefOut');
      if (oAtt) oAtt.textContent = '×' + Number(a.att).toFixed(2);
      if (oDef) oDef.textContent = '×' + Number(a.def).toFixed(2);
      const fin = $('#adj' + cap + 'Final');
      if (fin) {
        const f = adjFactors(side);
        const on = Math.abs(f.att - 1) > 1e-9 || Math.abs(f.def - 1) > 1e-9;
        fin.className = 'adj-final' + (on ? ' on' : '');
        fin.textContent = on
          ? '进球 λ ×' + f.att.toFixed(2) + '　失球 λ ×' + f.def.toFixed(2)
          : '无修正';
      }
    });
  }

  function resetAdj(side) {
    const a = adjSide(side);
    a.picks = {};
    a.att = 1;
    a.def = 1;
    renderAdj();
  }

  // 数据总结里的一键预设（如「保级生死战」）：勾选对应侧预设（已勾则取消）并重算
  function quickAdjPreset(btn) {
    const side = btn.dataset.side === 'away' ? 'away' : 'home';
    const id = btn.dataset.id || '';
    const preset = ADJ_PRESETS.find((p) => p.id === id);
    if (!preset) return;
    const a = adjSide(side);
    if (a.picks[id]) delete a.picks[id];
    else a.picks[id] = 1;
    renderAdj();
    schedule(120);
    toast((a.picks[id] ? '已勾选' : '已取消') + '「' + preset.label + '」（' +
      (side === 'home' ? '主队' : '客队') + '）');
  }

  // ---------------------------------------------------------------- 球队搜索
  // 精确 100 > 开头 80 > 包含 60 > 子序列 40 > 不匹配 -1
  function matchScore(name, q) {
    if (!q) return 1;
    const n = name.toLowerCase();
    const s = q.toLowerCase();
    if (n === s) return 100;
    if (n.indexOf(s) === 0) return 80;
    const i = n.indexOf(s);
    if (i > 0) return Math.max(41, 60 - i);
    let k = 0;
    for (let j = 0; j < n.length && k < s.length; j++) {
      if (n.charAt(j) === s.charAt(k)) k += 1;
    }
    return k === s.length ? 40 : -1;
  }

  function markMatch(name, q) {
    if (!q) return esc(name);
    const i = name.toLowerCase().indexOf(q.toLowerCase());
    if (i < 0) return esc(name);
    return esc(name.slice(0, i)) + '<b>' + esc(name.slice(i, i + q.length)) + '</b>' +
      esc(name.slice(i + q.length));
  }

  function openMenu(side, query) {
    const menu = $('#' + side + 'Menu');
    if (!menu) return;
    const q = String(query || '').trim();
    const cur = state.params[side];
    const rows = (state.teams || [])
      .map((t) => ({ t: t, s: matchScore(t, q) }))
      .filter((x) => x.s > 0)
      .sort((a, b) => (b.s - a.s) || a.t.localeCompare(b.t, 'zh'))
      .slice(0, 80)
      .map((x) => '<div class="team-option' + (x.t === cur ? ' is-on' : '') +
        '" data-side="' + side + '" data-team="' + esc(x.t) + '">' + markMatch(x.t, q) + '</div>');
    menu.innerHTML = rows.length
      ? rows.join('')
      : '<div class="team-empty">没找到「' + esc(q) + '」</div>';
    menu.classList.add('open');
    menu.scrollTop = 0;
    highlightMenu(side, 0);
  }

  function closeMenus() {
    $$('.team-menu').forEach((m) => m.classList.remove('open'));
  }

  function menuOptions(side) {
    const menu = $('#' + side + 'Menu');
    return menu ? $$('.team-option', menu) : [];
  }

  function highlightMenu(side, idx) {
    const opts = menuOptions(side);
    if (!opts.length) return;
    const i = Math.max(0, Math.min(idx, opts.length - 1));
    opts.forEach((o, k) => o.classList.toggle('is-cursor', k === i));
    opts[i].scrollIntoView({ block: 'nearest' });
  }

  function cursorIndex(side) {
    return menuOptions(side).findIndex((o) => o.classList.contains('is-cursor'));
  }

  function chooseTeam(side, team) {
    state.params[side] = team;
    state.params.matchLeague = '';        // 手动换队后不再对应对阵表那场赛事
    const input = $('#' + side + 'Input');
    if (input) input.value = team;
    // 两队撞车：把另一侧换成候选里的第一支不同球队
    const other = side === 'home' ? 'away' : 'home';
    if (state.params[other] === team) {
      const alt = (state.teams || []).find((t) => t !== team) || '';
      state.params[other] = alt;
      const oi = $('#' + other + 'Input');
      if (oi) oi.value = alt;
    }
    closeMenus();
    renderAdj();
    schedule(60);
  }

  function applyControls() {
    $('#halfLife').value = state.params.halfLife;
    $('#ridge').value = state.params.ridge;
    $('#neutralChk').checked = state.params.neutral;
    $('#halfLifeOut').textContent = state.params.halfLife + ' 天';
    $('#ridgeOut').textContent = Number(state.params.ridge).toFixed(2);
    renderAdj();
  }

  function syncTeams(teams, home, away) {
    state.teams = Array.isArray(teams) ? teams.slice() : [];
    const put = (sel, v) => {
      const el = $(sel);
      if (!el || document.activeElement === el) return;
      if (el.value !== (v || '')) el.value = v || '';
    };
    put('#homeInput', home);
    put('#awayInput', away);
    renderTeamOptions();
    renderAdj();
  }

  // ---------------------------------------------------------------- 自动调参
  async function autoTune() {
    const btn = $('#tuneBtn');
    if (btn.disabled) return;
    const label = btn.innerHTML;
    btn.disabled = true;
    btn.textContent = '调参中…（约 1 分钟）';
    try {
      const body = { dataFile: state.params.dataFile };
      if (state.params.dataFile === MANUAL_KEY) body.matches = state.matches;
      const r = await api('/api/tune', body, { timeout: 360000 });
      state.params.halfLife = r.halfLife;
      state.params.ridge = r.ridge;
      try {
        localStorage.setItem('footdad.halfLife', String(r.halfLife));
        localStorage.setItem('footdad.ridge', String(r.ridge));
      } catch (err) { /* 忽略 */ }
      applyControls();
      const base = r.baseLogloss != null ? '，默认参数 ' + r.baseLogloss.toFixed(4) : '';
      toast('自动调参：半衰期 ' + r.halfLife + ' 天 / 岭正则 ' +
        Number(r.ridge).toFixed(2) + '（验证 ' + r.matches + ' 场，对数损失 ' +
        r.logloss.toFixed(4) + base + '）');
      runAnalysis();
    } catch (e) {
      toast('调参失败：' + e.message, true);
    } finally {
      btn.disabled = false;
      btn.innerHTML = label;
    }
  }

  // ---------------------------------------------------------------- 分析
  let debounceTimer = null;
  let analysisSeq = 0;      // 分析请求序号：切换对阵/改参数后，旧请求的结果一律丢弃
  function schedule(ms) {
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(runAnalysis, ms == null ? 300 : ms);
  }

  function payload() {
    const p = state.params;
    const hf = adjFactors('home');
    const af = adjFactors('away');
    const body = {
      dataFile: p.dataFile,
      home: p.home,
      away: p.away,
      neutral: p.neutral,
      homeAttAdj: hf.att,
      homeDefAdj: hf.def,
      awayAttAdj: af.att,
      awayDefAdj: af.def,
      halfLife: p.halfLife,
      ridge: p.ridge,
      maxGoals: 10,
      leagueAuto: state.leagueAuto,
      matchLeague: p.matchLeague || '',
    };
    if (p.dataFile === MANUAL_KEY) body.matches = state.matches;
    return body;
  }

  async function runAnalysis() {
    clearTimeout(debounceTimer);
    const seq = ++analysisSeq;
    if (state.busy) {
      state.pending = true;
      if (state.analyzeAbort) {
        try { state.analyzeAbort.abort(); } catch (err) { /* 忽略 */ }
      }
      return;
    }
    state.busy = true;
    setBusy(true);
    setStatus('计算中…', 'busy');
    const body = payload();
    const bodyKey = JSON.stringify(body);
    // 回包时若已有更新的请求，或用户已改动对阵/参数，这次结果就过期了
    const isStale = () => seq !== analysisSeq || JSON.stringify(payload()) !== bodyKey;
    const ac = new AbortController();
    state.analyzeAbort = ac;
    try {
      // 分析结果与市场专家状态一起拿：专家卡要展示每个玩法的验证 LogLoss
      const [d, expStatus] = await Promise.all([
        api('/api/analyze', body, { timeout: 30000, signal: ac.signal }),
        api('/api/experts', undefined, { timeout: 15000, signal: ac.signal }).catch(() => null),
      ]);
      if (isStale()) return;
      state.experts = expStatus;
      state.result = d;
      state.params.home = d.fixture.home;
      state.params.away = d.fixture.away;
      state.leagueAvg = d.meta.leagueAvg;
      state.dataHtml = null;
      // 对阵变了：旧的赛前情报不再适用（同时中止还在路上的旧请求）
      if (state.intel && state.intel.key !== intelKey()) {
        state.intel = null;
        if (state.intelAbort) {
          try { state.intelAbort.abort(); } catch (err) { /* 忽略 */ }
          state.intelAbort = null;
        }
      }
      syncTeams(d.teams, d.fixture.home, d.fixture.away);
      renderTopMeta(d.meta);
      renderNameNotice(d.meta);
      renderAnalysis(d);
      if (state.tab === 'rank') renderRank(d.rank, d.meta);   // 实力榜切到该页时才渲染
      refreshHomeSummary();
      $('#modelHint').textContent = 'ρ ' + num(d.meta.rho, 3);
      setStatus('已更新 · ' + d.meta.elapsedMs + ' ms' + (d.meta.cached ? ' · 缓存' : ' · 重新拟合'), 'ok');
      // 赛前情报自动预取：每个对阵只自动触发一次，后台进行不阻塞主分析
      // （失败时卡片里照常给出原因与重试，不影响分析结果）
      if (state.params.home && state.params.away && state.intelAutoKey !== intelKey()) {
        state.intelAutoKey = intelKey();
        loadIntel();
      }
    } catch (e) {
      if (isStale()) return;
      const shortManual = state.params.dataFile === MANUAL_KEY && state.matches.length < 10;
      setStatus(shortManual ? '等数据' : '计算失败', shortManual ? 'busy' : 'err');
      if (!shortManual) toast((e && e.message) || '分析失败', true);
      if (shortManual) {
        $('#view-analysis').innerHTML =
          '<div class="empty"><span class="big">✎</span>' +
          '<div>还没有足够的比分数据</div>' +
          '<div style="font-size:12px;max-width:460px;line-height:1.9">' +
          '在左侧「添加球队」里录入比赛：填队名，每行一场填对手和比分，<br>' +
          '也可以导入比分 CSV。至少 30 场后模型才比较可靠。</div></div>';
      } else {
        $('#view-analysis').innerHTML = '<div class="error-box">' + esc((e && e.message) || '分析失败') +
          '<div style="margin-top:12px"><button class="btn mini" type="button" data-act="reload-analysis">重试分析</button></div></div>';
      }
    } finally {
      if (state.analyzeAbort === ac) state.analyzeAbort = null;
      state.busy = false;
      setBusy(false);
      if (state.pending || isStale()) {
        state.pending = false;
        runAnalysis();
      }
    }
  }

  function switchTab(tab) {
    if (!tab) return;
    state.tab = tab;
    $$('#tabs .tab').forEach((b) => b.classList.toggle('is-active', b.dataset.tab === tab));
    $$('.view').forEach((v) => v.classList.toggle('is-active', v.id === 'view-' + tab));
    if (tab === 'data') renderData(false);
    if (tab === 'rank') {
      if (state.result) renderRank(state.result.rank, state.result.meta);
      else {
        const rv = $('#view-rank');
        if (rv && !rv.innerHTML) rv.innerHTML = '<div class="empty"><span class="big">◌</span>' +
          '<div>正在等待分析结果…</div></div>';
      }
    }
    if (tab === 'home') { renderHome(); loadHome(); }
    if (tab === 'players') { renderPlayers(); loadPlayers(); }
    if (tab === 'ai') renderAi();
    if (tab === 'kb') renderKb();
    if (tab === 'aistack') renderAiStack();
    if (tab === 'backtest' && !$('#btRun')) renderBacktestShell();
    if (tab === 'compare') renderCompare();
    if (tab === 'standings') renderStandings();
    if (tab === 'leagues') renderLeagues();
  }

  function renderTopMeta(m) {
    const manual = m.mode === 'manual';
    $('#topMeta').innerHTML = [
      manual ? '<span class="pill green">● 手动录入数据</span>'
        : '<span class="pill green">● 模型就绪</span>',
      '<span class="pill">样本 <b>' + m.nMatches + '</b> 场 · <b>' + m.nTeams + '</b> 队</span>',
      '<span class="pill">参考日 <b>' + m.refDate + '</b></span>',
      '<span class="pill">ρ <b>' + num(m.rho, 3) + '</b></span>',
      '<span class="pill">主场 ×<b>' + num(m.homeAdvMult, 3) + '</b></span>',
      m.homeAwaySplit
        ? '<span class="pill" title="每队平均 ' + num(m.gamesPerTeam, 1) + ' 场，已按主客场分别估计强度">主客拆分 <b>开</b></span>'
        : '',
    ].join('');
  }

  // ---------------------------------------------------------------- 渲染工具
  const card = (title, note, body, span) =>
    '<section class="card ' + (span || 'span-12') + '">' +
      '<div class="card-head"><div class="card-title"><i></i>' + title + '</div>' +
      (note ? '<span class="card-note">' + note + '</span>' : '') + '</div>' +
      body +
    '</section>';

  // ---------------------------------------------------------------- 主视图
  function renderAnalysis(d) {
    const view = $('#view-analysis');
    const expM = (d.experts && d.experts.markets) || {};
    const expTag = (k) => (expM[k] === 'expert' ? ' · <span class="exp-pill">专家校准</span>'
      : expM[k] === 'ai' ? ' · <span class="exp-pill ai">AI 融合</span>' : '');
    view.innerHTML = '<div class="grid">' +
      heroCard(d) +
      kpiRow(d) +
      card('竞彩胜平负', '输入市场赔率即算 EV' + expTag('1x2'), oneXTwo(d), 'span-5') +
      card('比分概率矩阵', '行=主队进球 · 列=客队进球', heatmap(d), 'span-7') +
      card('竞彩让球胜平负', '让球数加到主队比分上' + expTag('hcap'), hcapIntTable(d), 'span-5') +
      card('竞彩总进球数', '0~7+ 共 8 个选项' + expTag('goals'), goalsTable(d), 'span-7') +
      card('竞彩半全场胜平负', '半场结果 × 全场结果' + expTag('htft'), halfFullBlock(d), 'span-7') +
      card('竞彩比分', 'Top 8 + 胜/平/负其他', scoreList(d), 'span-5') +
      card('综合判定', '只按竞彩玩法给出参考', verdictBlock(d), 'span-7') +
      card('竞彩半场胜平负', '上半场 45 分钟 · ' +
        (d.half && d.half.basis ? '进球占比按 ' + d.half.basis + ' 场半场比分估计'
          : '进球期望取全场的 45%'), halfBlock(d), 'span-12') +
      card('数据总结', '模型读出的关键信息', summaryBlock(d), 'span-7') +
      card('购入建议', '按模型概率和市场赔率', adviceBlock(d), 'span-5') +
      card('推理因素拆解', 'λ = 联赛基准 × 进攻 × 对手防守 × 主场 × 联赛强度 × 赛前修正',
        factorsBlock(d), 'span-12') +
      card('市场专家', '每个玩法一个独立模型 · 逐市场验证决定启用或回退矩阵', expertsBlock(d), 'span-12') +
      card('近期状态', '最近 5 场 · 可一键折算进赛前修正', recentFormBlock(d), 'span-12') +
      card('赛前情报', 'ESPN / FPL · 预计首发 / 伤停 / 对位评分', intelBlock(d), 'span-12') +
      card('历史交锋', '按当前对阵的主客视角统计', h2hBlock(d), 'span-12') +
    '</div>';
    restoreOdds();
  }

  // ---------------------------------------------------------------- 市场专家
  const EXP_LABELS = { '1x2': '胜平负', goals: '总进球', btts: '双方均进球', hcap: '让球', htft: '半全场' };

  function expertsBlock(d) {
    const ex = d.experts || {};
    const st = state.experts || null;        // /api/experts 回的明细（含 AI 层）
    const aiSt = (st && st.ai) || null;
    const mods = ex.markets || {};
    const rows = Object.keys(EXP_LABELS).map((k) => {
      const mode = mods[k] || 'matrix';
      const det = (st && st.markets && st.markets[k]) || {};
      const detAI = (aiSt && aiSt.markets && aiSt.markets[k]) || {};
      let infoText = '';
      let gainCls = '';
      if (k === 'hcap' && det.buckets) {
        infoText = (det.bucketsUsed || 0) + ' / ' + (det.buckets || 0) + ' 条让球线启用';
      } else if (mode === 'ai' && detAI.prodLL != null && detAI.aiLL != null) {
        const gain = (1 - detAI.aiLL / detAI.prodLL) * 100;
        gainCls = gain >= 0 ? ' up' : ' down';
        infoText = '验证 LogLoss ' + num(detAI.prodLL, 4) + ' → ' + num(detAI.aiLL, 4) +
          '（' + (gain >= 0 ? '+' : '') + gain.toFixed(2) + '% · 网络占 ' +
          Math.round((detAI.w || 0) * 100) + '%）';
      } else if (det.baseLL != null && det.expertLL != null) {
        const gain = (1 - det.expertLL / det.baseLL) * 100;
        gainCls = gain >= 0 ? ' up' : ' down';
        infoText = '验证 LogLoss ' + num(det.baseLL, 4) + ' → ' + num(det.expertLL, 4) +
          '（' + (gain >= 0 ? '+' : '') + gain.toFixed(2) + '%）';
      } else if (detAI.reason) {
        infoText = detAI.reason;
      } else if (det.reason) {
        infoText = det.reason;
      }
      const modeTxt = mode === 'expert' ? '专家模型' : (mode === 'ai' ? 'AI 融合' : '矩阵');
      return '<div class="exp-row">' +
        '<span class="exp-name">' + EXP_LABELS[k] + '</span>' +
        '<span class="exp-mode ' + mode + '">' + modeTxt + '</span>' +
        '<span class="exp-ll' + gainCls + '">' + esc(infoText) + '</span></div>';
    }).join('');
    let aiPill = '';
    if (aiSt && aiSt.trained) {
      const aiOn = Object.keys(aiSt.markets || {}).filter((k) => aiSt.markets[k].enabled);
      aiPill = '<span class="pill ' + (aiOn.length ? 'green' : '') + '">AI 融合层：' +
        (aiOn.length ? '启用 ' + aiOn.map((k) => EXP_LABELS[k] || k).join('、')
          : '已评估 · 无市场达到启用门槛') + '</span>';
    }
    const head = ex.trained
      ? '<div class="exp-meta"><span class="pill green">● 已训练</span>' +
        '<span class="pill">' + esc(ex.trainedAt || '') + '</span>' +
        '<span class="pill">时间前向样本 ' + ((st && st.n) || '—') + ' 场</span>' + aiPill + '</div>'
      : '<div class="exp-meta"><span class="pill">● 未训练 · 所有玩法暂时由比分矩阵派生</span></div>';
    return '<div class="exp-wrap">' + head +
      '<div class="exp-table">' + rows + '</div>' +
      '<div class="exp-act"><button class="rf-btn" type="button" data-act="exp-train">' +
        (ex.trained ? '重新训练市场专家 + AI 层' : '训练市场专家 + AI 层') + '</button>' +
        '<span class="exp-hint">时间前向样本 → 线性校准（专家）+ 小神经网络（AI 融合）；' +
        '首次约 1~1.5 分钟，样本缓存后约 40 秒</span></div>' +
      '<div class="exp-note">两层各自按验证集门槛自动启用或回退矩阵（专家需优于矩阵 0.2%，AI 层再优于 0.3%）；' +
        '未达门槛的玩法保持原状，无需手动干预。</div>' +
      '</div>';
  }

  async function trainExperts() {
    const btn = $('[data-act="exp-train"]');
    if (btn) { btn.disabled = true; btn.textContent = '训练中…（首次约 1~1.5 分钟）'; }
    setStatus('训练市场专家 + AI 层…', 'busy');
    try {
      const r = await api('/api/experts/train', payload(), { timeout: 180000 });
      state.experts = r.status || null;
      const on = Object.keys(r.markets || {}).filter((k) => r.markets[k].enabled)
        .map((k) => EXP_LABELS[k] || k);
      const aiOn = Object.entries((r.ai && r.ai.markets) || {})
        .filter((x) => x[1].enabled).map((x) => EXP_LABELS[x[0]] || x[0]);
      toast('训练完成：' + (on.length ? '启用 ' + on.join('、') + ' 专家' : '无专家门槛达标') +
        '；AI 融合层' + (aiOn.length ? '启用 ' + aiOn.join('、') : '无市场达到启用门槛'));
      await runAnalysis();
    } catch (e) {
      toast('训练失败：' + e.message, true);
      setStatus('训练失败', 'err');
      if (btn) { btn.disabled = false; btn.textContent = '重新训练市场专家 + AI 层'; }
    }
  }

  // 联赛 pill：同联赛「X 联赛内部」；跨联赛（含未分配虚拟强度）显示强度修正倍数
  function leaguePill(f) {
    const hl = f.homeLeague, al = f.awayLeague;
    if (hl && al && hl === al) {
      return '<span class="pill" title="同联赛对阵，联赛强度自动抵消，预测只由两队实力决定">' +
        esc(hl) + ' 联赛内部</span>';
    }
    if (hl && al && hl !== al) {
      const tip = f.leagueDynamic
        ? '跨联赛对阵：强度已按 ' + (f.leagueGames || 0) + ' 场跨联赛比赛动态校准，λ 按强度比修正（主队视角）'
        : '跨联赛对阵：当前使用配置中的固定强度，λ 按强度比修正（主队视角）';
      return '<span class="pill gold" title="' + esc(tip) + '">' +
        esc(hl) + ' vs ' + esc(al) + ' · 强度修正 ×' + num(f.leagueRatio) + '</span>';
    }
    if (f.unknownSide) {
      const sideTxt = f.unknownSide === 'home' ? '主队' : '客队';
      const us = Number(f.unknownStrength);
      const tip = '跨联赛对阵：' + sideTxt + '未分配联赛，按虚拟强度 ' +
        (isFinite(us) ? num(us, 2) : '0.65') + ' 计' +
        (f.leagueDynamic
          ? '（已按 ' + (f.leagueGames || 0) + ' 场跨联赛比赛动态校准）'
          : '') +
        '，λ 按强度比修正（主队视角）；可在「联赛」页给球队分配联赛';
      return '<span class="pill gold" title="' + esc(tip) + '">' +
        esc(hl || '未分配') + ' vs ' + esc(al || '未分配') +
        ' · 强度修正 ×' + num(f.leagueRatio) + '</span>';
    }
    if (!hl && !al) {
      return '<span class="pill" title="两队都未分配联赛，按同一虚拟强度计，强度自动抵消；可在「联赛」页给球队分配联赛">' +
        '两队均未分配联赛</span>';
    }
    if (hl) return '<span class="pill" title="主队所属联赛">' + esc(hl) + '</span>';
    if (al) return '<span class="pill" title="客队所属联赛">' + esc(al) + '</span>';
    return '';
  }

  function heroCard(d) {
    const f = d.fixture, L = d.lambdas, o = d.outcomes;
    const rk = Object.fromEntries((d.rank || []).map((r) => [r.team, r]));
    const rH = rk[f.home] || {}, rA = rk[f.away] || {};
    const tags = ['<span class="pill">' + d.meta.dataMatches + ' 场样本</span>'];
    if (f.neutral) tags.push('<span class="pill">中立场</span>');
    const lgTag = leaguePill(f);
    if (lgTag) tags.push(lgTag);
    if (Number(d.drawBoost) > 1.0001) {
      tags.push('<span class="pill" title="独立泊松会系统性低估平局，模型按拟合数据自适应上调平局概率（矩阵级补偿，比分/让球/总进球全部自洽）">平局校准 ×' + num(d.drawBoost, 3) + '</span>');
    }
    const hAtt = Number(f.homeAttAdj) || 1, hDef = Number(f.homeDefAdj) || 1;
    const aAtt = Number(f.awayAttAdj) || 1, aDef = Number(f.awayDefAdj) || 1;
    if (hAtt !== 1 || hDef !== 1) {
      tags.push('<span class="pill">主队修正 进球 ×' + num(hAtt, 2) + ' · 失球 ×' + num(hDef, 2) + '</span>');
    }
    if (aAtt !== 1 || aDef !== 1) {
      tags.push('<span class="pill">客队修正 进球 ×' + num(aAtt, 2) + ' · 失球 ×' + num(aDef, 2) + '</span>');
    }

    const seg = (cls, p, label) =>
      '<div class="prob-seg ' + cls + '" style="width:' + (p * 100).toFixed(2) + '%">' +
        '<span class="v">' + pct(p) + '</span>' +
        (p > 0.085 ? '<span class="k">' + label + '</span>' : '') +
      '</div>';

    return '<section class="card hero span-12">' +
      '<div class="hero-top">' +
        '<span>' + esc(d.meta.dataName) + ' · 参考日 ' + d.meta.refDate +
        ' · 联赛场均 ' + num(d.meta.leagueAvg, 2) + ' 球</span>' +
        '<span class="tags">' + tags.join('') + '</span>' +
      '</div>' +
      '<div class="hero-body">' +
        '<div class="team home">' +
          tbadge(f.home, 'crest-lg') +
          '<span class="name" data-open-team="' + esc(f.home) + '" title="点击查看 ' + esc(f.home) + ' 的球队卡">' + esc(f.home) + '</span>' +
          '<span class="lam">λ <b>' + num(L.home) + '</b> · 进攻指数 <b>' + num(rH.attack) + '</b></span>' +
        '</div>' +
        '<div class="score-box">' +
          '<div class="score"><span class="h">' + Math.round(L.home) + '</span>' +
          '<em>:</em><span class="a">' + Math.round(L.away) + '</span></div>' +
          '<div class="caption">预测比分</div>' +
        '</div>' +
        '<div class="team away">' +
          tbadge(f.away, 'crest-lg') +
          '<span class="name" data-open-team="' + esc(f.away) + '" title="点击查看 ' + esc(f.away) + ' 的球队卡">' + esc(f.away) + '</span>' +
          '<span class="lam">λ <b>' + num(L.away) + '</b> · 进攻指数 <b>' + num(rA.attack) + '</b></span>' +
        '</div>' +
      '</div>' +
      '<div class="prob-wrap"><div class="prob-bar">' +
        seg('home', o.home.p, '主胜') + seg('draw', o.draw.p, '平局') + seg('away', o.away.p, '客胜') +
      '</div></div>' +
      '<div class="hero-foot" id="heroFoot">' + HERO_FOOT_HTML + '</div>' +
    '</section>';
  }

  const HERO_FOOT_HTML =
    '<button class="log-btn ai-hero-btn" data-act="ai-explain" type="button">AI 解读本场</button>' +
    '<button class="log-btn" data-act="log" type="button">＋ 记下赛果</button>' +
    '<span class="log-note">AI 解读会调用本地模型工具；踢完了把实际比分记入数据源，模型会自动重新拟合</span>';

  // ---------------------------------------------------------------- 记下赛果
  function todayIso() {
    const t = new Date();
    const p = (x) => (x < 10 ? '0' + x : '' + x);
    return t.getFullYear() + '-' + p(t.getMonth() + 1) + '-' + p(t.getDate());
  }

  function openLogForm() {
    const d = state.result;
    const foot = $('#heroFoot');
    if (!d || !foot) return;
    const f = d.fixture;
    foot.innerHTML =
      '<div class="log-form">' +
        '<span class="lg-label">记下赛果</span>' +
        '<input class="lg-date" type="date" value="' + todayIso() + '" title="比赛日期">' +
        '<span class="lg-team">' + esc(f.home) + '</span>' +
        '<input class="lg-hg" type="number" min="0" max="30" inputmode="numeric" placeholder="0" title="主队进球">' +
        '<span class="lg-dash">-</span>' +
        '<input class="lg-ag" type="number" min="0" max="30" inputmode="numeric" placeholder="0" title="客队进球">' +
        '<span class="lg-team">' + esc(f.away) + '</span>' +
        '<span class="lg-ht" title="半场比分（可选）：填了模型会用它校准上半场进球占比">半 ' +
          '<input class="lg-hth" type="number" min="0" max="30" inputmode="numeric" placeholder="—">' +
          '<span class="lg-dash">-</span>' +
          '<input class="lg-hta" type="number" min="0" max="30" inputmode="numeric" placeholder="—">' +
        '</span>' +
        '<button class="lg-save" data-act="log-save" type="button">记入数据源</button>' +
        '<button class="lg-cancel" data-act="log-cancel" type="button">取消</button>' +
      '</div>';
    const hg = foot.querySelector('.lg-hg');
    if (hg) hg.focus();
  }

  function closeLogForm() {
    const foot = $('#heroFoot');
    if (foot) foot.innerHTML = HERO_FOOT_HTML;
  }

  async function saveLoggedResult() {
    const d = state.result;
    const foot = $('#heroFoot');
    if (!d || !foot) return;
    const box = foot.querySelector('.log-form');
    if (!box) return;
    const f = d.fixture;
    const date = normDate(box.querySelector('.lg-date').value);
    const hg = parseInt(box.querySelector('.lg-hg').value, 10);
    const ag = parseInt(box.querySelector('.lg-ag').value, 10);
    if (!date) { toast('日期不对，要 YYYY-MM-DD', true); return; }
    if (!(hg >= 0 && hg <= 30) || !(ag >= 0 && ag <= 30)) {
      toast('两个比分都要填，0~30 之间', true);
      return;
    }
    const hth = box.querySelector('.lg-hth').value.trim();
    const hta = box.querySelector('.lg-hta').value.trim();
    let ht = '';
    if (hth !== '' || hta !== '') {
      const a = parseInt(hth, 10);
      const b = parseInt(hta, 10);
      if (!(a >= 0 && a <= 30) || !(b >= 0 && b <= 30)) {
        toast('半场比分两个数字都要填，0~30 之间', true);
        return;
      }
      if (a > hg || b > ag) { toast('半场比分不能大于全场比分', true); return; }
      ht = a + '-' + b;
    }
    const btn = box.querySelector('.lg-save');
    if (btn.disabled) return;
    btn.disabled = true;
    btn.textContent = '保存中…';
    try {
      if (state.params.dataFile === MANUAL_KEY) {
        const dup = state.matches.some((x) => String(x.date) === date && x.home === f.home &&
          x.away === f.away && Number(x.hg) === hg && Number(x.ag) === ag);
        if (dup) throw new Error('这场已经在录入列表里了');
        state.matches.push({ date: date, home: f.home, away: f.away, hg: hg, ag: ag, ht: ht });
        state.matches.sort((a, b) => String(a.date).localeCompare(String(b.date)));
        saveManual();
        renderManual();
        paintDatasetMeta(MANUAL_KEY);
        toast('已记下 ' + f.home + ' ' + hg + '-' + ag + ' ' + f.away + '（本地录入）');
      } else {
        await api('/api/match/add', {
          dataFile: state.params.dataFile,
          date: date, home: f.home, away: f.away, hg: hg, ag: ag, ht: ht || null,
        });
        refreshDatasets();
        toast('已记下 ' + f.home + ' ' + hg + '-' + ag + ' ' + f.away + '，数据文件已备份');
      }
      state.pending = false;
      runAnalysis();
    } catch (e) {
      btn.disabled = false;
      btn.textContent = '记入数据源';
      toast(e.message, true);
    }
  }

  // ---------------------------------------------------------------- 历史交锋
  function h2hBlock(d) {
    const h = d.h2h || { games: 0, recent: [] };
    if (!h.games) {
      return '<div class="h2h-empty">' +
        '<span class="big">∅</span>' +
        '<div>两队在当前数据源里还没有交手记录</div>' +
        '<div class="s">赛后点上方「记下赛果」，下一场就会出现在这里</div></div>';
    }
    const f = d.fixture;
    const row = (m) => {
      const cls = m.res === 'W' ? 'W' : (m.res === 'D' ? 'D' : 'L');
      const txt = { W: '胜', D: '平', L: '负' }[m.res];
      return '<div class="h2h-row">' +
        '<span class="fr ' + cls + '">' + txt + '</span>' +
        '<span class="h2h-date">' + esc(m.date) + '</span>' +
        '<span class="h2h-pair">' +
          '<span class="team-link" data-open-team="' + esc(m.home) + '" title="点击查看 ' + esc(m.home) + ' 的球队卡">' + esc(m.home) + '</span>' +
          ' <b>' + m.hg + '-' + m.ag + '</b> ' +
          '<span class="team-link" data-open-team="' + esc(m.away) + '" title="点击查看 ' + esc(m.away) + ' 的球队卡">' + esc(m.away) + '</span>' +
        '</span>' +
      '</div>';
    };
    return '<div class="h2h-kpis">' +
        '<div class="h2h-kpi"><div class="k">交手</div><div class="v">' + h.games + '</div><div class="s">场</div></div>' +
        '<div class="h2h-kpi green"><div class="k">' + esc(f.home) + ' 胜</div><div class="v">' +
          h.homeWins + '</div><div class="s">场均进 ' + num(h.avgHome) + '</div></div>' +
        '<div class="h2h-kpi"><div class="k">平局</div><div class="v">' + h.draws + '</div><div class="s">均进 ' +
          num(h.avgHome) + ' / ' + num(h.avgAway) + '</div></div>' +
        '<div class="h2h-kpi blue"><div class="k">' + esc(f.away) + ' 胜</div><div class="v">' +
          h.awayWins + '</div><div class="s">场均进 ' + num(h.avgAway) + '</div></div>' +
        '<div class="h2h-kpi gold"><div class="k">场均总进球</div><div class="v">' +
          num(h.avgHome + h.avgAway) + '</div><div class="s">双方合计</div></div>' +
      '</div>' +
      '<div class="h2h-list">' + h.recent.map(row).join('') + '</div>' +
      '<p class="card-note" style="margin:10px 0 0">胜/平/负按当前对阵的主客视角统计，最多显示最近 8 次交手。</p>';
  }

  // ---------------------------------------------------------------- 近期状态
  // 最近 5 场战绩 + 一键折算进赛前修正。模型本身不自动使用状态项：
  // 120 天时间衰减已吸收状态信息，样本外评估显示再加显式状态项没有增益。
  function recentFormBlock(d) {
    const rf = d.recentForm;
    if (!rf || !rf.home || !rf.away) return '<div class="dim">—</div>';
    const side = (key, name) => {
      const r = rf[key];
      if (!r || !r.n) {
        return '<div class="rf-side">' +
          '<div class="rf-head"><span class="rf-team">' + esc(name) + '</span></div>' +
          '<div class="rf-sum dim">数据源里还没有该队的比赛</div></div>';
      }
      const chips = r.games.map((g) =>
        '<span class="rf-chip ' + g.res + '" title="' + esc(g.date) + ' · ' + g.venue + '场对阵 ' +
          esc(g.opp) + ' · ' + esc(g.score) + '">' + { W: '胜', D: '平', L: '负' }[g.res] + '</span>').join('');
      const fr = r.points / (r.n * 3);
      const tone = fr >= 0.65 ? 'hot' : (fr <= 0.30 ? 'cold' : '');
      const toneTxt = fr >= 0.65 ? '状态火热' : (fr <= 0.30 ? '状态低迷' : '状态中性');
      return '<div class="rf-side">' +
        '<div class="rf-head">' +
          '<span class="rf-team">' + esc(name) + '</span>' +
          '<span class="rf-sum">近 ' + r.n + ' 场 <b>' + r.w + '胜' + r.d + '平' + r.l + '负</b>' +
            ' · 场均进 <b>' + num(r.gfAvg) + '</b> 失 <b>' + num(r.gaAvg) + '</b>' +
            ' · <span class="rf-tone ' + tone + '">' + toneTxt + '</span></span>' +
        '</div>' +
        '<div class="rf-games">' + chips + '</div>' +
        ((d.formShift && d.formShift[key] && d.formShift[key].sig)
          ? '<div class="rf-shift">较此前 ' + d.formShift[key].prevN + ' 场变化明显：场均进 ' +
            num(d.formShift[key].prevGf) + '→' + num(d.formShift[key].recentGf) +
            '、失 ' + num(d.formShift[key].prevGa) + '→' + num(d.formShift[key].recentGa) +
            '（换血信号，见数据总结）</div>'
          : '') +
        '<div class="rf-act">' +
          '<button class="rf-btn" type="button" data-act="form-adj" data-side="' + key + '">按状态自动修正</button>' +
        '</div>' +
      '</div>';
    };
    return '<div class="rf-wrap">' + side('home', d.fixture.home) + side('away', d.fixture.away) + '</div>' +
      '<p class="fx-note">模型靠 120 天时间衰减吸收状态信息（1324 场样本外评估显示再加显式状态项没有增益），' +
      '所以状态不自动进模型。想手动折算：点「按状态自动修正」，近 5 场积分率 ≥65% 记「状态火热」、' +
      '≤30% 记「近期状态差」，写入赛前修正后立即重算，可随时取消。若近 5 场与本队此前战绩相比攻防突变' +
      '（z≥2 且差 ≥0.5 球），会标出「换血信号」，可在「数据总结」里一键把半衰期调到 60 天，' +
      '让近期比赛主导参数（全局设置，可用左侧滑块随时调回）。</p>';
  }

  function autoFormAdj(side) {
    const d = state.result;
    const r = d && d.recentForm && d.recentForm[side];
    if (!r || !r.n) { toast('这场比赛没有近期战绩', true); return; }
    const a = adjSide(side);
    delete a.picks.hot;
    delete a.picks.bad;
    const fr = r.points / (r.n * 3);
    const team = side === 'home' ? d.fixture.home : d.fixture.away;
    const line = team + ' 近 ' + r.n + ' 场 ' + r.w + '胜' + r.d + '平' + r.l + '负';
    if (fr >= 0.65) {
      a.picks.hot = 1;
      toast(line + '，已按「状态火热」计入修正');
    } else if (fr <= 0.30) {
      a.picks.bad = 1;
      toast(line + '，已按「近期状态差」计入修正');
    } else {
      toast(line + '，状态中性，未做修正');
    }
    renderAdj();
    schedule(120);
  }

  // 换血信号的一键操作：把半衰期调到 60 天，让近期比赛主导参数（全局设置，滑块可调回）
  function shortenHalfLife() {
    const cur = Number(state.params.halfLife) || 120;
    if (cur <= 60) { toast('当前半衰期已是 ' + cur + ' 天，近期权重已经较高'); return; }
    state.params.halfLife = 60;
    try { localStorage.setItem('footdad.halfLife', '60'); } catch (err) { /* 忽略 */ }
    const inp = $('#halfLife'), out = $('#halfLifeOut');
    if (inp) inp.value = 60;
    if (out) out.textContent = '60 天';
    schedule(120);
    toast('半衰期已从 ' + cur + ' 天调到 60 天，更看重近期数据；用完可在左侧滑块调回');
  }

  // ---------------------------------------------------------------- 赛前情报
  // 从 ESPN 公共数据接口抓常规首发与伤停（后端 intel.py），折算成赛前修正建议。
  // 显式动作触发：点按钮才发请求（首次可能 2~30 秒），不影响主分析速度。
  function intelKey() {
    return (state.params.home || '') + '|' + (state.params.away || '');
  }

  const INTEL_TYPE = {
    predicted: '预计首发',
    standard: '官方首发',
    squad: '常规首发 · 估算',
  };

  // 伤停类型中文化（后端伤停类型原值 → 中文）
  const INTEL_ABSENT_TYPE = {
    injury: '伤病', suspension: '停赛', doubtful: '存疑', illness: '生病',
    knock: '轻伤', fatigue: '疲劳', international: '国家队',
    'international duty': '国家队征召', loan: '租借', unavailable: '缺阵', other: '其他',
  };
  function intelAbsentType(t) {
    const k = String(t || '').trim().toLowerCase();
    return INTEL_ABSENT_TYPE[k] || t || '';
  }

  // 两队当前首发名单（用于对比「应用修正之后」阵容是否临场变化）
  function intelStarters(x) {
    const names = (p) => ((p && p.starters) || []).map((s) => s.name).filter(Boolean);
    return { home: names(x.home), away: names(x.away) };
  }

  // 已应用修正后临场阵容又变了：官方首发公布 / 名单换人 / 建议系数变化 → 提醒重新确认
  function intelChangeHtml(x, hn, an) {
    const ap = state.intelApplied;
    if (!ap || ap.key !== intelKey()) return '';
    const m = x.match || {};
    const s = x.suggest || {};
    const curType = m.lineupType || '';
    const names = intelStarters(x);
    const swap = (oldNames, newNames) => {
      const oldSet = new Set(oldNames || []);
      const newSet = new Set(newNames || []);
      return {
        out: (oldNames || []).filter((n) => !newSet.has(n)),
        in: (newNames || []).filter((n) => !oldSet.has(n)),
      };
    };
    const swaps = [[hn, swap(ap.home, names.home)], [an, swap(ap.away, names.away)]]
      .filter((pair) => pair[1].out.length || pair[1].in.length);
    const official = ap.lineupType !== curType && curType === 'standard';
    const coefChanged = ['homeAttAdj', 'homeDefAdj', 'awayAttAdj', 'awayDefAdj']
      .some((k) => Math.abs((Number(ap.suggest && ap.suggest[k]) || 1) - (Number(s[k]) || 1)) > 1e-9);
    if (!official && !swaps.length && !coefChanged) return '';
    const lines = [];
    if (official) {
      lines.push('官方首发已公布（原修正基于' + (INTEL_TYPE[ap.lineupType] || '旧版阵容') + '）');
    }
    swaps.forEach((pair) => {
      const label = pair[0];
      const d = pair[1];
      const bits = [];
      if (d.in.length) bits.push('换上 ' + d.in.slice(0, 3).join('、') + (d.in.length > 3 ? ' 等 ' + d.in.length + ' 人' : ''));
      if (d.out.length) bits.push('换下 ' + d.out.slice(0, 3).join('、') + (d.out.length > 3 ? ' 等 ' + d.out.length + ' 人' : ''));
      lines.push(label + '：' + bits.join('，'));
    });
    if (coefChanged && !official && !swaps.length) lines.push('最新情报的建议系数已变化');
    if (coefChanged && (official || swaps.length)) lines.push('建议系数已按新阵容重算');
    return '<div class="intel-change">' +
      '<div class="intel-change-body"><b>临场阵容有变</b>：已应用的修正基于旧情报' +
        '<div class="intel-change-detail">' + lines.map(esc).join('<br>') + '</div></div>' +
      '<button class="rf-btn" data-act="intel-adj" type="button">按最新情报更新修正</button>' +
    '</div>';
  }

  function intelBlock() {
    const it = state.intel;
    const fresh = it && it.key === intelKey();
    if (!state.params.home || !state.params.away || !fresh) {
      return '<div class="intel-empty">' +
        '<div class="intel-intro">分析完成后会自动从 ESPN 抓取两队的常规首发与伤停名单（英超伤停由 FPL 补充），按「锋线 / 中场 / 防线 / 门将」' +
        '评分算出对位差，再折算成赛前修正系数。抓取失败不影响主分析。</div>' +
        '<div class="intel-act">' +
          '<button class="rf-btn" data-act="intel-load" type="button">获取赛前情报</button>' +
          '<span class="card-note">首次约 3~35 秒（ESPN / FPL 公开数据接口），5 分钟内重复查看直接读缓存</span>' +
        '</div></div>';
    }
    if (it.phase === 'loading') {
      return '<div class="intel-empty"><div class="intel-loading"><i></i>正在抓取赛前情报（ESPN / FPL）…' +
        '<span class="intel-wait" id="intel-wait">0 秒</span>' +
        '<span class="card-note">一般 3~30 秒；超时或限流会自动重试并回退最近缓存，请耐心等待</span></div></div>';
    }
    if (it.phase === 'error') {
      const noMap = /队名对照里没有「([^」]+)」/.exec(it.error || '');
      const mapRow = noMap
        ? '<div class="intel-map-row">' +
            '<span class="intel-map-label">绑定 ' + esc(noMap[1]) + ' 的英文名</span>' +
            '<input class="intel-map-cn" type="hidden" value="' + esc(noMap[1]) + '">' +
            '<input class="intel-map-en" placeholder="例如 Manchester City" spellcheck="false">' +
            '<button class="rf-btn" data-act="intel-map-save" type="button">绑定并重试</button>' +
          '</div>'
        : '';
      return '<div class="intel-error">' +
        '<div class="intel-err-text">' + esc(it.error) + '</div>' + mapRow +
        '<button class="rf-btn ghost" data-act="intel-load" type="button">重试</button></div>';
    }
    return intelResult(it.data);
  }

  // 比赛内事件（红牌 / 点球）：赛前模型不包含；抓到比赛状态与事件时只展示提示
  function intelEventsHtml(ev, hn, an) {
    if (!ev || (!ev.started && !(ev.events || []).length)) return '';
    const list = ev.events || [];
    const c = ev.counts || {};
    const redN = (c.redHome || 0) + (c.redAway || 0);
    const penN = (c.penHome || 0) + (c.penAway || 0);
    const missN = (c.penMissHome || 0) + (c.penMissAway || 0);
    const sideName = (s) => (s === 'home' ? hn : s === 'away' ? an : '中立');
    const items = list.map((e) =>
      '<li><b>' + (e.time != null ? e.time + "'" : '—') + '</b> ' + esc(e.label) +
      (e.player ? ' · ' + esc(e.player) : '') +
      (e.side ? '（' + esc(sideName(e.side)) + '）' : '') + '</li>').join('');
    const stateTxt = ev.finished ? '比赛已结束' : (ev.live ? '比赛进行中' : '比赛已开赛');
    const warn = ev.finished
      ? '赛前模型不包含红牌、点球等比赛内事件，本页赛前概率只是开赛前的判断，复盘时请结合上述事件看。'
      : '赛前模型不包含红牌、点球等比赛内事件，比赛进行中不要直接套用本页概率；出现红牌后可在左侧给被罚下一方勾「少打一人（红牌）」粗估（整场平均口径）。';
    return '<div class="intel-events' + (redN ? ' has-red' : '') + '">' +
      '<div class="intel-events-head">' +
        '<span class="pill ' + (redN ? 'red' : 'gold') + '">' + stateTxt + '</span>' +
        '<b>比赛内事件</b>' +
        (redN ? '<span class="pill red">红牌 ' + redN + ' 张</span>' : '') +
        (penN ? '<span class="pill gold">点球 ' + penN + ' 次</span>' : '') +
        (missN ? '<span class="pill gold">点球未进 ' + missN + ' 次</span>' : '') +
        (!list.length ? '<span class="card-note">ESPN 暂未记录红牌或点球</span>' : '') +
      '</div>' +
      (items ? '<ul class="intel-events-list">' + items + '</ul>' : '') +
      '<div class="intel-events-note">' + warn + '</div>' +
    '</div>';
  }

  function intelResult(x) {
    const m = x.match || {};
    const hp = x.home || {}, ap = x.away || {};
    const mh = (x.mapped && x.mapped.home) || {}, ma = (x.mapped && x.mapped.away) || {};
    const hn = mh.cn || m.home || '主队';
    const an = ma.cn || m.away || '客队';
    const dateTxt = String(m.date || '').slice(0, 10);
    const mode = INTEL_TYPE[m.lineupType] || '';
    const cache = x.cache || {};
    const gotTxt = String(cache.cachedAt || '').slice(11, 16);
    const staleBar = cache.stale
      ? '<div class="intel-stale"><span>实时抓取失败（超时或数据源限流），以下是 ' +
          esc(String(cache.cachedAt || '较早')).slice(0, 16) + ' 的缓存结果，仅供参考。</span>' +
          '<button class="rf-btn ghost" data-act="intel-load" data-force="1" type="button">重新获取</button></div>'
      : '';
    const head = '<div class="intel-meta">' +
      '<span class="pill">' + esc(m.league || '赛事未知') + '</span>' +
      (dateTxt ? '<span class="pill">' + esc(dateTxt) + ' UTC</span>' : '') +
      (mode ? '<span class="pill ' + (m.lineupType === 'squad' ? 'gold' : 'green') + '">' + esc(mode) + '</span>' : '') +
      (gotTxt && !cache.stale ? '<span class="pill">获取于 ' + esc(gotTxt) + '</span>' : '') +
      (cache.stale ? '' : '<button class="intel-refetch" data-act="intel-load" data-force="1" type="button" ' +
        'title="强制重抓最新阵容（官方首发公布后用这里更新）">重新获取</button>') +
      (m.lineupType === 'squad'
        ? '<span class="card-note">本场预计首发尚未发布（一般赛前 1~2 天更新），以下为两队当前常规首发与伤停画像</span>'
        : '') +
    '</div>';
    const v = x.venue || {};
    const venueBits = [];
    if (v.stadium) {
      const extra = [];
      if (v.capacity) extra.push(v.capacity + ' 座');
      if (v.surface) extra.push(v.surface === 'grass' ? '草皮' : esc(v.surface));
      venueBits.push('<span>球场 ' + esc(v.stadium) + (v.city ? ' · ' + esc(v.city) : '') +
        (extra.length ? '（' + extra.join(' · ') + '）' : '') + '</span>');
    }
    if (v.referee) venueBits.push('<span>裁判 ' + esc(v.referee) + '</span>');
    const venueLine = venueBits.length
      ? '<div class="intel-venue">' + venueBits.join('') + '</div>' : '';
    const changeLine = intelChangeHtml(x, hn, an);
    const eventsLine = intelEventsHtml(x.events, hn, an);

    const gcell = (p, k) => (p.groups && p.groups[k] != null ? num(p.groups[k], 2) : '—');
    const star = (v) => (v == null ? '' : '<span class="intel-star">' + num(v, 2) + '</span>');
    const cmpRow = (label, hv, av) =>
      '<tr><td class="strong">' + label + '</td>' +
      '<td class="mono">' + (hv || '—') + '</td>' +
      '<td class="mono">' + (av || '—') + '</td></tr>';
    const table = '<div class="table-wrap"><table class="data intel-cmp">' +
      '<thead><tr><th>对位</th><th>' + esc(hn) + '</th><th>' + esc(an) + '</th></tr></thead>' +
      '<tbody>' +
        cmpRow('阵型', esc(hp.formation || '—'), esc(ap.formation || '—')) +
        cmpRow('锋线', gcell(hp, 'att'), gcell(ap, 'att')) +
        cmpRow('中场', gcell(hp, 'mid'), gcell(ap, 'mid')) +
        cmpRow('防线', gcell(hp, 'def'), gcell(ap, 'def')) +
        cmpRow('门将', gcell(hp, 'gk'), gcell(ap, 'gk')) +
        cmpRow('综合均分', star(hp.avg), star(ap.avg)) +
        cmpRow('短板（<6.6）', String(hp.weak == null ? '—' : hp.weak + ' 人'),
          String(ap.weak == null ? '—' : ap.weak + ' 人')) +
      '</tbody></table></div>';

    const absent = (p, name) => {
      const list = p.absent || [];
      if (!list.length) return '<div class="intel-side"><div class="intel-side-head">' + esc(name) + '</div>' +
        '<div class="intel-none">暂无伤停记录</div>' +
        '<div class="intel-none-note">ESPN / FPL 暂未收录该队伤停信息</div></div>';
      const rows = list.slice(0, 8).map((a) => {
        const note = [intelAbsentType(a.type), a.return].filter(Boolean).join(' · ');
        const tip = a.detail ? ' title="' + esc(a.detail) + '"' : '';
        return '<div class="intel-abs' + (a.key ? ' key' : '') + '"' + tip + '>' +
          '<span class="intel-abs-name">' + esc(a.name) + '</span>' +
          (a.rating != null ? '<span class="intel-abs-score">' + num(a.rating, 2) + '</span>' : '') +
          '<span class="intel-abs-note">' + esc(note) + '</span>' +
        '</div>';
      }).join('');
      const more = list.length > 8
        ? '<div class="intel-none-note">共 ' + list.length + ' 人，仅显示前 8 人</div>' : '';
      return '<div class="intel-side"><div class="intel-side-head">' + esc(name) + '</div>' + rows + more + '</div>';
    };

    const s = x.suggest || {};
    const pctEdge = (v) => (v == null ? '—' : (v >= 0 ? '+' : '') + (v * 100).toFixed(1) + '%');
    const adjLine = '<div class="intel-adj">' +
      '<div class="intel-adj-row"><span class="intel-adj-team">' + esc(hn) + '</span>' +
        '<span class="intel-adj-kv">进球 <b>×' + num(s.homeAttAdj, 2) + '</b></span>' +
        '<span class="intel-adj-kv">失球 <b>×' + num(s.homeDefAdj, 2) + '</b></span>' +
        '<span class="intel-adj-edge">对位差 ' + pctEdge(s.edgeHome) + '</span></div>' +
      '<div class="intel-adj-row"><span class="intel-adj-team">' + esc(an) + '</span>' +
        '<span class="intel-adj-kv">进球 <b>×' + num(s.awayAttAdj, 2) + '</b></span>' +
        '<span class="intel-adj-kv">失球 <b>×' + num(s.awayDefAdj, 2) + '</b></span>' +
        '<span class="intel-adj-edge">对位差 ' + pctEdge(s.edgeAway) + '</span></div>' +
      '<div class="intel-adj-act">' +
        '<button class="rf-btn" data-act="intel-adj" type="button">应用为赛前修正</button>' +
        '<span class="card-note">对位差是「锋线+中场均分 ≈ 对方防线均分」的评分差，含伤停扣减；点应用后可在左侧微调</span>' +
      '</div></div>';

    const basisParts = [];
    if (hp.basis === 'stats' || ap.basis === 'stats') {
      basisParts.push('ESPN 没有球员赛季评分，评分按本赛季出场 / 进球 / 助攻 / 扑救等数据估算（幅度已打折）');
    }
    if (hp.basis === 'value' || ap.basis === 'value') {
      basisParts.push('部分球员数据不足，已用基准分兜底估算（幅度已打折）');
    }
    const basisNote = basisParts.length
      ? '<p class="fx-note">' + basisParts.join('；') + '。</p>' : '';
    return staleBar + head + venueLine + eventsLine + changeLine + table +
      '<div class="intel-absent">' + absent(hp, hn) + absent(ap, an) + '</div>' +
      adjLine + basisNote;
  }

  async function loadIntel(force) {
    const it = state.intel;
    const key = intelKey();
    if (!force && it && it.phase === 'loading' && it.key === key) return;
    if (!state.params.home || !state.params.away) return;
    if (state.intelAbort) {
      try { state.intelAbort.abort(); } catch (err) { /* 忽略 */ }
    }
    const ac = new AbortController();
    state.intelAbort = ac;
    const req = { key: key, phase: 'loading' };
    state.intel = req;
    if (state.result) renderAnalysis(state.result);
    // 加载计时：只更新小节点文字，不重绘整页
    const t0 = Date.now();
    const timer = setInterval(() => {
      const el = document.getElementById('intel-wait');
      const cur = state.intel;
      if (!el || !cur || cur.key !== key || cur.phase !== 'loading') {
        clearInterval(timer);
        return;
      }
      el.textContent = Math.round((Date.now() - t0) / 1000) + ' 秒';
    }, 1000);
    try {
      const q = '/api/intel?home=' + encodeURIComponent(state.params.home) +
        '&away=' + encodeURIComponent(state.params.away) + (force ? '&refresh=1' : '');
      const d = await api(q, undefined, { timeout: 65000, signal: ac.signal });
      if (state.intel !== req) return;   // 已换对阵，丢弃旧响应
      state.intel = { key: key, phase: 'done', data: d };
    } catch (e) {
      if (state.intel !== req) return;
      if (e && e.name === 'AbortError') return;    // 被新请求取消，不展示错误
      state.intel = { key: key, phase: 'error', error: (e && e.message) || '赛前情报获取失败' };
    } finally {
      clearInterval(timer);
      if (state.intelAbort === ac) state.intelAbort = null;
    }
    if (state.result && state.intel && state.intel.key === intelKey()) renderAnalysis(state.result);
  }

  function applyIntelAdj() {
    const it = state.intel;
    if (!it || it.phase !== 'done' || it.key !== intelKey()) return;
    const s = it.data.suggest || {};
    ['home', 'away'].forEach((side) => {
      const a = adjSide(side);
      a.picks = {};                    // 清掉旧预设，避免与对位修正重复叠加
      a.att = Number(s[side + 'AttAdj']) || 1;
      a.def = Number(s[side + 'DefAdj']) || 1;
    });
    // 记下应用时的阵容与系数：之后官方首发公布 / 名单变化时据此提醒重新确认
    const st = intelStarters(it.data);
    state.intelApplied = {
      key: it.key,
      lineupType: (it.data.match && it.data.match.lineupType) || '',
      home: st.home, away: st.away,
      suggest: {
        homeAttAdj: s.homeAttAdj, homeDefAdj: s.homeDefAdj,
        awayAttAdj: s.awayAttAdj, awayDefAdj: s.awayDefAdj,
      },
    };
    renderAdj();
    schedule(120);
    toast('已应用赛前情报修正：' + state.params.home + ' 进球 ×' + num(s.homeAttAdj, 2) +
      ' · ' + state.params.away + ' 进球 ×' + num(s.awayAttAdj, 2));
  }

  async function saveIntelMap(btn) {
    const row = btn.closest('.intel-map-row');
    if (!row) return;
    const cn = row.querySelector('.intel-map-cn').value.trim();
    const en = row.querySelector('.intel-map-en').value.trim();
    if (!en) { toast('先填英文名', true); return; }
    btn.disabled = true;
    try {
      const r = await api('/api/teammap', { cn: cn, en: en });
      toast('已绑定：' + r.cn + ' → ' + r.en);
      loadIntel();
    } catch (e) {
      btn.disabled = false;
      toast('绑定失败：' + e.message, true);
    }
  }

  function kpiRow(d) {
    const L = d.lambdas, v = d.verdict;
    return '<div class="kpis span-12">' +
      '<div class="kpi"><div class="k">预期总进球</div><div class="v">' + num(L.total) +
        '</div><div class="s">主 ' + num(L.home) + ' · 客 ' + num(L.away) + '</div></div>' +
      '<div class="kpi ' + (L.diff >= 0 ? 'green' : 'blue') + '"><div class="k">净胜球期望</div><div class="v">' +
        signed(L.diff) + '</div><div class="s">' + (L.diff >= 0 ? '主队占优' : '客队占优') + '</div></div>' +
      '<div class="kpi gold"><div class="k">最可能比分</div><div class="v">' + v.topScore +
        '</div><div class="s">领先优势 ' + pct((d.scores[0] ? d.scores[0].p : 0)) + '</div></div>' +
      '<div class="kpi"><div class="k">竞彩让球推荐</div><div class="v">' + fmtLine(v.hcapPick.line) +
        '</div><div class="s">让胜 ' + pct(v.hcapPick.pWin) + ' · 让负 ' + pct(v.hcapPick.pLose) + '</div></div>' +
    '</div>';
  }

  function intervalStrip(d) {
    const u = d && d.uncertainty;
    if (!u || !u.outcomes || !u.lambdas) return '';
    const o = u.outcomes, L = u.lambdas;
    const pr = (s) => (s && s.low != null && s.high != null) ? pct(s.low) + ' ~ ' + pct(s.high) : '—';
    const lm = (s) => (s && s.low != null && s.high != null) ? num(s.low, 2) + ' ~ ' + num(s.high, 2) : '—';
    const conf = u.confidence ? Math.round(u.confidence * 100) : 90;
    return '<div class="unc-strip" title="参数估计不确定性经蒙特卡洛传播得到；不包含单场偶然性与伤停等模型外信息，不是胜负保证">' +
      '<span class="unc-tag">' + conf + '% 预测区间</span>' +
      '<span class="unc-item">主胜 <b>' + pr(o.home) + '</b></span>' +
      '<span class="unc-item">平局 <b>' + pr(o.draw) + '</b></span>' +
      '<span class="unc-item">客胜 <b>' + pr(o.away) + '</b></span>' +
      '<span class="unc-item">λ 总进球 <b>' + lm(L.total) + '</b></span>' +
      '<span class="unc-item">大 2.5 <b>' + pr(u.over25) + '</b></span>' +
      '<span class="unc-item">BTTS <b>' + pr(u.btts) + '</b></span>' +
      '</div>';
  }

  function oneXTwo(d) {
    const o = d.outcomes;
    state.prob = { home: o.home.p, draw: o.draw.p, away: o.away.p };
    const row = (key, label, x) =>
      '<tr data-outcome="' + key + '">' +
        '<td class="strong">' + label + '</td>' +
        '<td class="mono strong">' + pct(x.p) +
          '<div class="mv-cell dim">去水 —</div></td>' +
        '<td class="mono">' + odd(x.fair) + '</td>' +
        '<td><input class="odds-input" data-key="1x2:' + key + '" placeholder="—" inputmode="decimal"></td>' +
        '<td class="ev-cell dim">—</td>' +
        '<td class="kelly-cell dim">—</td>' +
      '</tr>';
    return '<div class="table-wrap"><table class="data">' +
      '<thead><tr><th>结果</th><th>概率 / 市场去水</th><th>公平</th><th>市场赔率</th><th>期望</th><th>凯利</th></tr></thead>' +
      '<tbody>' + row('home', '主胜', o.home) + row('draw', '平局', o.draw) + row('away', '客胜', o.away) +
      '</tbody></table></div>' +
      intervalStrip(d) +
      '<div class="odds-meta" id="oddsMeta"></div>' +
      '<div class="odds-rate">' +
        '<label for="payoutRate">竞彩返还率</label>' +
        '<span class="rate-field"><input id="payoutRate" type="number" min="10" max="100" step="0.5" value="' +
          esc(String(state.payoutRate)) + '" inputmode="decimal"><span>%</span></span>' +
        '<span class="dim">（折算用，对应抽水 <b id="payoutVigOut">' + pct(1 - payoutFrac()) + '</b>）</span>' +
        '<button class="rf-btn sum-act" type="button" data-act="rate-sync" id="rateSync" hidden>套用反推值</button>' +
      '</div>' +
      '<p class="card-note" style="margin:8px 0 0">公平 = 1 ÷ 模型概率（无抽水理论值）。' +
      '「竞彩返还率」用于其它玩法表：竞彩参考赔率 = 公平赔率 × 返还率；' +
      '填齐三项官方赔率后自动反推实际返还率与去水概率（不同玩法可分别改这个比例）。' +
      '凯利建议取 1/4 注。' +
      (d.uncertainty ? ' 上方预测区间来自参数标准误的蒙特卡洛传播，只反映参数估计误差，不包含单场偶然性。' : '') +
      '</p>';
  }

  function heatmap(d) {
    const M = d.matrix;
    const n = M.length;
    const flat = M.flat();
    const max = Math.max.apply(null, flat) || 1;
    let best = { p: -1, i: 0, j: 0 };
    const cells = [];
    for (let i = 0; i < n; i++) {
      for (let j = 0; j < n; j++) {
        const p = M[i][j];
        if (p > best.p) best = { p: p, i: i, j: j };
        cells.push({ p: p, i: i, j: j });
      }
    }
    const alpha = (p) => 0.035 + 0.92 * Math.pow(p / max, 0.65);

    let html = '<div class="heat" style="grid-template-columns:20px repeat(' + n + ',minmax(0,1fr))">';
    html += '<span></span>';
    for (let i = 0; i < n; i++) html += '<span class="heat-axis">' + i + '</span>';
    for (let i = 0; i < n; i++) {
      html += '<span class="heat-axis y">' + i + '</span>';
      for (let j = 0; j < n; j++) {
        const p = M[i][j];
        const cls = 'cell' + (i === j ? ' diag' : '') +
          (i === best.i && j === best.j ? ' peak' : '');
        html += '<div class="' + cls + '" style="--a:' + alpha(p).toFixed(3) + '" ' +
          'title="' + esc(d.fixture.home) + ' ' + i + ' - ' + j + ' ' + esc(d.fixture.away) +
          ' · ' + pct(p, 2) + '"></div>';
      }
    }
    html += '</div>';
    html += '<div class="heat-axis-label"><span>↑ 主队进球</span><span>客队进球 →</span></div>';
    return html;
  }

  function hcapIntTable(d) {
    const pick = d.verdict.hcapPick;
    const rows = d.hcapInt.map((h) => {
      const best = Math.max(h.pWin, h.pDraw, h.pLose);
      return '<tr' + (h.line === pick.line ? ' class="is-value"' : '') + '>' +
        '<td class="strong mono">' + esc(d.fixture.home) + ' ' + fmtLine(h.line) +
          (h.line === pick.line ? ' <span class="adv-tag">推荐</span>' : '') + '</td>' +
        '<td class="mono ' + (h.pWin === best ? 'pos' : '') + '">' + pct(h.pWin) + '</td>' +
        '<td class="mono ' + (h.pDraw === best ? 'pos' : '') + '">' + pct(h.pDraw) + '</td>' +
        '<td class="mono ' + (h.pLose === best ? 'pos' : '') + '">' + pct(h.pLose) + '</td>' +
        '<td class="mono dim">' + odd(h.fairWin) + ' / ' + odd(h.fairDraw) + ' / ' + odd(h.fairLose) +
          '<div class="fair-ref" data-fair="' + fairAttr([h.fairWin, h.fairDraw, h.fairLose]) + '">' +
          esc(refText([h.fairWin, h.fairDraw, h.fairLose])) + '</div></td>' +
      '</tr>';
    }).join('');
    return '<div class="table-wrap"><table class="data">' +
      '<thead><tr><th>让球</th><th>让胜</th><th>让平</th><th>让负</th><th>公平 / 竞彩参考</th></tr></thead>' +
      '<tbody>' + rows + '</tbody></table></div>' +
      '<p class="card-note" style="margin:10px 0 0">让球数加到主队比分上：-1 表示主队先让一球。' +
      '推荐线取模型公平让球线最近的整数让球。公平赔率 = 1 ÷ 概率（无抽水理论值）；' +
      '竞彩参考 = 公平赔率 × 胜平负卡片里的「竞彩返还率」（默认 70%）。' +
      '官方赔率高于参考说明水位好于该档平均，要正期望仍需高于公平赔率。</p>';
  }

  function goalsTable(d) {
    const rows = d.goals || [];
    const pick = d.verdict.goalPick || {};
    const max = Math.max.apply(null, rows.map((r) => r.p)) || 1;
    const body = rows.map((r) => {
      const on = String(r.k) === String(pick.k);
      const w = Math.max(2, (r.p / max) * 100);
      return '<tr' + (on ? ' class="is-value"' : '') + '>' +
        '<td class="strong mono">' + (r.k === '7+' ? '7+ 球' : r.k + ' 球') + '</td>' +
        '<td><span class="goal-track"><i style="width:' + w.toFixed(1) + '%"></i></span></td>' +
        '<td class="mono strong">' + pct(r.p) + '</td>' +
        '<td class="mono">' + odd(r.fair) +
          '<div class="fair-ref" data-fair="' + fairAttr(r.fair) + '">' +
          esc(refText(r.fair)) + '</div></td>' +
      '</tr>';
    }).join('');
    return '<div class="table-wrap"><table class="data">' +
      '<thead><tr><th>选项</th><th>概率分布</th><th>概率</th><th>公平 / 竞彩参考</th></tr></thead>' +
      '<tbody>' + body + '</tbody></table></div>' +
      '<p class="card-note" style="margin:10px 0 0">竞彩总进球数共 8 个选项，总进球 7 球及以上统一按 7+ 结算。' +
      '公平赔率 = 1 ÷ 概率（无抽水理论值）；竞彩参考 = 公平赔率 × 胜平负卡片里的「竞彩返还率」（默认 70%）。</p>';
  }

  function scoreList(d) {
    const list = (d.scores || []).slice(0, 8);
    const so = d.scoreOther || null;
    const others = so ? [['胜其他', so.home], ['平其他', so.draw], ['负其他', so.away]] : [];
    const max = Math.max.apply(null, list.map((s) => s.p)
      .concat(others.map((x) => x[1].p))) || 1;
    const body = list.map((s, i) =>
      '<div class="score-item' + (i === 0 ? ' is-top' : '') + '">' +
        '<span class="sc">' + s.score + '</span>' +
        '<span class="track"><i style="width:' + Math.max(2, (s.p / max) * 100) + '%"></i></span>' +
        '<span class="pc">' + pct(s.p, 2) + '</span>' +
      '</div>').join('');
    const rest = others.map((x) =>
      '<div class="score-item is-other">' +
        '<span class="sc">' + x[0] + '</span>' +
        '<span class="track"><i style="width:' + Math.max(2, (x[1].p / max) * 100) + '%"></i></span>' +
        '<span class="pc">' + pct(x[1].p, 2) + '</span>' +
      '</div>').join('');
    return '<div class="score-list">' + body + rest + '</div>' +
      '<p class="card-note" style="margin:10px 0 0">竞彩比分共 31 个选项，表中未列出的比分统一归入「胜其他 / 平其他 / 负其他」。</p>';
  }

  function verdictBlock(d) {
    const f = d.fixture, L = d.lambdas, v = d.verdict, o = d.outcomes;
    const leanText = v.lean.key === 'home'
      ? '主胜 <span class="hl-green">' + pct(v.lean.p) + '</span>'
      : v.lean.key === 'away'
        ? '客胜 <span class="hl-blue">' + pct(v.lean.p) + '</span>'
        : '平局 <span class="hl-gold">' + pct(v.lean.p) + '</span>';
    const items = [
      '<b>胜负倾向：</b>' + leanText + '，三项概率 ' +
        pct(o.home.p) + ' / ' + pct(o.draw.p) + ' / ' + pct(o.away.p) + '。',
      '<b>预期比分：</b>' + esc(v.predScore) + ' 附近，最可能单比分 <span class="hl-gold">' +
        v.topScore + '</span>（总进球期望 ' + num(L.total) + '）。',
      '<b>竞彩让球胜平负：</b>' + esc(f.home) + ' ' + fmtLine(v.hcapPick.line) +
        '（让胜 ' + pct(v.hcapPick.pWin) + ' / 让平 ' + pct(v.hcapPick.pDraw) +
        ' / 让负 ' + pct(v.hcapPick.pLose) + '）。负号 = 主队先让球。',
      '<b>竞彩总进球数：</b>最可能 <span class="hl-gold">' + String(v.goalPick.k) +
        ' 球</span>（' + pct(v.goalPick.p) + '，公平赔率 ' + odd(v.goalPick.fair) + '）。',
      '<b>竞彩半全场：</b>最可能 <span class="hl-gold">' + v.halfFullPick.key +
        '</span>（' + pct(v.halfFullPick.p) + '，公平赔率 ' + odd(v.halfFullPick.fair) + '）。',
    ];
    return '<div class="verdict-list">' + items.map((t, i) =>
      '<div class="verdict-item"><span class="idx">' + (i + 1) + '</span><span>' + t + '</span></div>'
    ).join('') + '</div>';
  }

  // ---------------------------------------------------------------- 半场胜平负
  function halfBlock(d) {
    const h = d.half;
    if (!h) return '<div class="h2h-empty"><div>这个结果没有半场推算数据</div></div>';
    const o = h.outcomes;
    const seg = (cls, p, label) =>
      '<div class="prob-seg ' + cls + '" style="width:' + (p * 100).toFixed(2) + '%">' +
        '<span class="v">' + pct(p) + '</span>' +
        (p > 0.06 ? '<span class="k">' + label + '</span>' : '') +
      '</div>';
    const list = (h.scores || []).slice(0, 5);
    const max = list.length ? list[0].p : 1;
    const rows = list.map((s, i) =>
      '<div class="score-item' + (i === 0 ? ' is-top' : '') + '">' +
        '<span class="sc">' + s.score + '</span>' +
        '<span class="track"><i style="width:' + Math.max(2, (s.p / max) * 100) + '%"></i></span>' +
        '<span class="pc">' + pct(s.p, 2) + '</span>' +
      '</div>').join('');
    const kpis = [
      ['半场期望', num(h.lambdas.home) + ' : ' + num(h.lambdas.away), '上半场进球期望', ''],
      ['最可能比分', esc(h.topScore), '概率 ' + pct(h.scores[0].p), 'gold'],
      ['半场 0-0', pct(h.score00), '两队半场都没进球', ''],
      ['大 0.5 球', pct(h.over05), '半场至少 1 球', 'green'],
      ['大 1.5 球', pct(h.over15), '半场至少 2 球', 'blue'],
    ].map((x) => '<div class="kpi ' + x[3] + '"><div class="k">' + x[0] + '</div>' +
      '<div class="v">' + x[1] + '</div><div class="s">' + x[2] + '</div></div>').join('');
    const fair = (k, label) => label + ' ' + pct(o[k].p) + '（公平 ' + odd(o[k].fair) +
      ' / <span class="fair-ref" data-fair="' + fairAttr(o[k].fair) + '" data-prefix="参考 ">' +
      esc(refText(o[k].fair)) + '</span>）';
    return '<div class="half-wrap">' +
      '<div>' +
        '<div class="prob-bar half-bar">' +
          seg('home', o.home.p, '主胜') + seg('draw', o.draw.p, '平局') + seg('away', o.away.p, '客胜') +
        '</div>' +
        '<div class="kpis half-kpis">' + kpis + '</div>' +
      '</div>' +
      '<div class="half-side">' +
        '<div class="half-side-title">半场比分 Top 5</div>' +
        '<div class="score-list">' + rows + '</div>' +
        '<p class="half-fair">' + fair('home', '主') + ' · ' + fair('draw', '平') + ' · ' + fair('away', '客') + '</p>' +
      '</div>' +
    '</div>' +
    '<p class="card-note" style="margin:10px 0 0">按上半场 45 分钟推算：进球期望取全场的 ' +
      pct(h.share) + (h.basis
        ? '（由 ' + h.basis + ' 场带半场比分的历史比赛估计）'
        : '（数据里还没填半场比分，暂用常见值）') +
      '；半场平局概率通常明显高于全场平局，适合与「竞彩半全场」对照。</p>';
  }

  // ---------------------------------------------------------------- 竞彩半全场
  function halfFullBlock(d) {
    const hf = d.halfFull;
    if (!hf || !hf.rows) {
      return '<div class="h2h-empty"><div>这个结果没有半全场数据</div></div>';
    }
    const rows = hf.rows;
    const best = Math.max.apply(null, rows.map((r) => r.p)) || 1;
    const cell = (r) =>
      '<div class="hf-cell' + (r.p === best ? ' is-top' : '') + '">' +
        '<span class="hf-k">' + r.key + '</span>' +
        '<span class="hf-p">' + pct(r.p) + '</span>' +
        '<span class="hf-o">' + odd(r.fair) + '</span>' +
        '<span class="hf-o fair-ref" data-fair="' + fairAttr(r.fair) + '" data-prefix="参考 ">' +
          esc(refText(r.fair)) + '</span>' +
      '</div>';
    const grid = ['<span class="hf-corner"></span>'];
    ['全场胜', '全场平', '全场负'].forEach((t) => {
      grid.push('<span class="hf-head">' + t + '</span>');
    });
    [['半场胜', 0], ['半场平', 1], ['半场负', 2]].forEach((x) => {
      grid.push('<span class="hf-head y">' + x[0] + '</span>');
      for (let b = 0; b < 3; b++) grid.push(cell(rows[x[1] * 3 + b]));
    });
    return '<div class="hf-grid">' + grid.join('') + '</div>' +
      '<p class="card-note" style="margin:10px 0 0">每格为「半场 + 全场」：小字为公平赔率与竞彩参考（公平赔率 × 胜平负卡片的返还率）。' +
      '按上半场 ' + pct(hf.share) + '、下半场 ' + pct(1 - hf.share) +
      ' 的进球分配分两段推算，9 项合计 100%。</p>';
  }

  // ---------------------------------------------------------------- 数据总结
  function summaryBlock(d) {
    const f = d.fixture, L = d.lambdas, o = d.outcomes, v = d.verdict, m = d.meta;
    const h = d.h2h || { games: 0 };
    const rk = Object.fromEntries((d.rank || []).map((r) => [r.team, r]));
    const rankNo = {};
    (d.rank || []).forEach((r, i) => { rankNo[r.team] = i + 1; });
    const rH = rk[f.home] || {}, rA = rk[f.away] || {};
    const ps = [];

    if (rH.attack != null && rA.attack != null) {
      const gap = Math.abs(rH.overall - rA.overall) / Math.max(Math.min(rH.overall, rA.overall), 1e-9);
      ps.push('<b>实力底子：</b>' + esc(f.home) + ' 进攻指数 ' + num(rH.attack) + '、防守指数 ' + num(rH.defense) +
        '（越小越稳），实力榜第 ' + (rankNo[f.home] || '-') + '；' + esc(f.away) + ' 进攻指数 ' + num(rA.attack) +
        '、防守指数 ' + num(rA.defense) + '，实力榜第 ' + (rankNo[f.away] || '-') + '。' +
        (gap > 0.25 ? '整体实力差距明显，排名更容易兑现。'
          : gap > 0.1 ? '整体实力有小差距，但不算一边倒。' : '整体实力接近，临场变量影响更大。'));
    }

    const stTxt = (s) => (s
      ? esc(s.team) + ' 在' + esc(s.league) + ' ' + s.played + ' 场 ' + s.pts + ' 分，排第 ' +
        s.rank + '/' + s.total + '（场均 ' + num(s.ppg, 2) + ' 分，净胜球 ' + (s.gd > 0 ? '+' : '') + s.gd + '）'
      : null);
    const stParts = [stTxt((d.standings || {}).home), stTxt((d.standings || {}).away)].filter(Boolean);
    if (stParts.length) {
      ps.push('<b>联赛排名：</b>' + stParts.join('；') +
        '。按本赛季真实比赛结果统计的积分榜（只算同联赛内部比赛），与「联赛排名」页的全量累计口径不同，详情见「联赛排名」页。');
    }

    // 换血信号（近 5 场 vs 此前变化显著）：只提示 + 一键调短半衰期，不自动改模型
    const fsh = d.formShift || {};
    const shParts = [];
    [['home', fsh.home], ['away', fsh.away]].forEach((x) => {
      const s = x[1];
      if (!s || !s.sig) return;
      const bits = [];
      if (Math.abs(s.gfDelta) >= 0.5) {
        bits.push('场均进球 ' + num(s.prevGf) + '→' + num(s.recentGf) +
          '（' + (s.gfDelta > 0 ? '+' : '') + num(s.gfDelta) + '）');
      }
      if (Math.abs(s.gaDelta) >= 0.5) {
        bits.push('场均失球 ' + num(s.prevGa) + '→' + num(s.recentGa) +
          '（' + (s.gaDelta > 0 ? '+' : '') + num(s.gaDelta) + '）');
      }
      shParts.push(esc(s.team) + '近 ' + s.n + ' 场对比此前 ' + s.prevN + ' 场：' + bits.join('、'));
    });
    if (shParts.length) {
      const hl = Number(m.halfLife) || 120;
      ps.push('<b>换血信号：</b>' + shParts.join('；') +
        '。变化超出正常波动，可能经历换帅、主力更替或伤病回归。模型按 ' + hl +
        ' 天半衰期统一加权，旧比赛仍占一定权重：若判断该队确实大换血，可调短半衰期让近期比赛主导' +
        (hl > 60
          ? ' <button class="rf-btn sum-act" type="button" data-act="hl-short">把半衰期调到 60 天重算</button>' +
            '（全局设置，会影响所有分析，可用左侧滑块随时调回 120）。'
          : '（当前半衰期 ' + hl + ' 天已较短）。') +
        '实证上对这类球队自动降权旧数据没有稳定增益（见 README「模型原理」第三层补充 4），所以不自动改模型。');
    }

    // 特殊场景：杯赛 / 保级动机（模型不自动改 λ，给出提示 + 一键预设折算）
    const scn = d.scenario || {};
    if (scn.isCupName || scn.crossLeague || scn.lastCup) {
      const bits = [];
      if (scn.isCupName) bits.push('本场赛事「' + esc(scn.league) + '」是杯赛');
      if (scn.crossLeague) {
        bits.push('跨联赛对阵（' + esc(f.homeLeague || '未分配') + ' vs ' +
          esc(f.awayLeague || '未分配') + '，多为欧战 / 杯赛）');
      } else if (!bits.length && scn.lastCup) {
        bits.push('两队最近一次交手来自杯赛');
      }
      ps.push('<b>杯赛动机：</b>' + bits.join('；') +
        '。模型按常规实力计算，不内建赛制与轮换动机：两回合制首回合双方通常偏谨慎' +
        '（可勾「杯赛首回合」），次回合总比分落后者会压上（落后者勾「次回合落后搏命」，' +
        '领先者勾「次回合领先守成」）；单场淘汰注意加时 / 点球与轮换。');
    }
    const rel = scn.relegation || {};
    const relParts = [];
    [['home', rel.home], ['away', rel.away]].forEach((x) => {
      const r = x[1];
      if (!r) return;
      let t = esc(r.team) + '在' + esc(r.league) + '排第 ' + r.rank + '/' + r.total + '，处于降级区';
      if (r.gapToSafe != null) t += '（距安全区 ' + r.gapToSafe + ' 分）';
      t += '，已赛 ' + r.played + ' 场' + (r.late ? '，赛季后段保级压力大' : '，赛季尚早');
      relParts.push(t +
        ' <button class="rf-btn sum-act" type="button" data-act="adj-quick" data-side="' + x[0] +
        '" data-id="releg">' + (x[0] === 'home' ? '给主队' : '给客队') + '勾选「保级生死战」</button>');
    });
    if (relParts.length) {
      ps.push('<b>保级压力：</b>' + relParts.join('；') +
        '（名次按本赛季积分榜统计）。模型不会自动给保级动力加成，需要时用按钮或左侧「保级生死战」' +
        '预设折算，可随时取消。');
    }

    const scH = (d.schedule || {}).home, scA = (d.schedule || {}).away;
    if (scH && scA) {
      const scTxt = (s, name) => esc(name) + ' 近 30 天 ' + s.last30 + ' 场（跨赛 ' + s.cross + '）' +
        (s.daysSince != null ? '、距上一场 ' + s.daysSince + ' 天' : '');
      const loadGap = scH.last30 - scA.last30;
      ps.push('<b>赛程负担：</b>' + scTxt(scH, f.home) + '；' + scTxt(scA, f.away) + '。' +
        (Math.abs(loadGap) >= 2
          ? '两队近期比赛量差 ≥2 场，体能差异值得注意，可用左侧「轮换 / 体能」预设折算。'
          : '两队近期比赛量接近，赛程因素影响有限。') +
        '跨赛 = 欧冠 / 欧联 / 杯赛等跨联赛对阵（截至数据末日）；显式赛程项经样本外评估未进模型（见 README）。');
    }

    const avgGap = L.total - (m.leagueAvg || 0);
    ps.push('<b>比赛内事件：</b>模型只用赛前信息，不预测也来不及在赛中重算红牌、点球。' +
      '五联赛 2026-27 样本（656 场）里 16.0% 的场次出现红牌：主队被罚下时主胜率从 45% 降到 30%（场均 1.15 : 1.87），' +
      '客队被罚下时主胜率升到 70%（场均 2.35 : 0.87）；但用队史红黄牌率与裁判红牌率做滚动预测，验证 AUC 只有 0.52（≈随机），' +
      '所以不会进模型。比赛中出现红牌 / 点球后，本页赛前概率与 EV 应视为失效：需要粗估时给被罚下一方勾左侧' +
      '「少打一人（红牌）」预设（进球 ×0.67 / 失球 ×1.40，整场平均口径）；已开赛 / 结束的比赛，「赛前情报」卡片会列出 ' +
      'FotMob 的红牌与点球事件（实证见 README「模型原理」第三层补充 5）。');

    ps.push('<b>进球格局：</b>模型给出 ' + num(L.home) + ' : ' + num(L.away) + '，合计 <b>' +
      num(L.total) + '</b> 球，' +
      (avgGap > 0.3 ? '明显高于' : avgGap > 0.1 ? '略高于'
        : avgGap < -0.3 ? '明显低于' : avgGap < -0.1 ? '略低于' : '接近') +
      '联赛场均 ' + num(m.leagueAvg, 2) + ' 球' +
      (avgGap > 0.1 ? '，更容易打出大球' : avgGap < -0.1 ? '，进球偏少' : '') + '。');

    const sorted = [['主胜', o.home.p], ['平局', o.draw.p], ['客胜', o.away.p]].sort((a, b) => b[1] - a[1]);
    const gapP = sorted[0][1] - sorted[1][1];
    ps.push('<b>胜负判断：</b>' + sorted[0][0] + '概率最高（' + pct(sorted[0][1]) + '），' +
      (sorted[0][1] > 0.52 ? '优势比较明显' : gapP < 0.06 ? '三项胶着、胜负难料' : '只是小幅倾向') +
      '；最可能比分 ' + esc(v.topScore) + '（' + pct(d.scores.length ? d.scores[0].p : 0) + '）。');

    if (d.half) {
      const h1 = d.half.outcomes;
      const h1s = [['主胜', h1.home.p], ['平局', h1.draw.p], ['客胜', h1.away.p]].sort((a, b) => b[1] - a[1]);
      ps.push('<b>半场判断：</b>上半场 ' + h1s[0][0] + '概率最高（' + pct(h1s[0][1]) + '），三项 ' +
        pct(h1.home.p) + ' / ' + pct(h1.draw.p) + ' / ' + pct(h1.away.p) +
        '；最可能半场比分 ' + esc(d.half.topScore) + '（' + pct(d.half.scores[0].p) + '）' +
        (d.half.topScore === '0-0' ? '。' : '，半场 0-0 概率 ' + pct(d.half.score00) + '。'));
    }

    ps.push('<b>竞彩参考：</b>让球推荐 ' + esc(f.home) + ' ' + fmtLine(v.hcapPick.line) +
      '（让胜 ' + pct(v.hcapPick.pWin) + ' / 让平 ' + pct(v.hcapPick.pDraw) + ' / 让负 ' +
      pct(v.hcapPick.pLose) + '）；总进球最可能 ' + String(v.goalPick.k) + ' 球（' +
      pct(v.goalPick.p) + '）；半全场最可能 ' + v.halfFullPick.key + '（' +
      pct(v.halfFullPick.p) + '），双方都进球 ' + pct(d.btts.p) + '。');

    const ls = f.leagueStrength || {};
    if (f.unknownSide) {
      const sideTxt = f.unknownSide === 'home' ? '主队' : '客队';
      const unkTeam = f.unknownSide === 'home' ? f.home : f.away;
      const knownLg = f.unknownSide === 'home' ? f.awayLeague : f.homeLeague;
      const knownS = f.unknownSide === 'home' ? ls.away : ls.home;
      const us = Number(f.unknownStrength);
      let lgTxt = '<b>联赛修正：</b>' + esc(unkTeam) + '（' + sideTxt + '）未分配联赛，按虚拟强度 ' +
        (isFinite(us) ? num(us, 2) : '0.65') + ' 计';
      if (knownLg) {
        lgTxt += '，与 ' + esc(knownLg) +
          (knownS != null && isFinite(Number(knownS)) ? '（当前强度 ' + num(knownS, 2) + '）' : '') +
          ' 属跨联赛对阵';
      }
      lgTxt += '，进球期望已按强度比 ×' + num(f.leagueRatio, 3) + ' 修正';
      lgTxt += f.leagueDynamic
        ? '。强度按 ' + (f.leagueGames || 0) + ' 场跨联赛比赛动态校准（未分配球队按虚拟联赛参与），随数据自动更新；可在「联赛」页给未分配球队补上联赛。'
        : '。当前用固定强度（虚拟强度默认 0.65，可在「联赛」页给球队分配联赛）。';
      ps.push(lgTxt);
    } else if (!f.homeLeague && !f.awayLeague) {
      const us = Number(f.unknownStrength);
      ps.push('<b>联赛修正：</b>两队都未分配联赛，按同一虚拟强度 ' +
        (isFinite(us) ? num(us, 2) : '0.65') + ' 计，强度自动抵消，预测只由两队实力决定；可在「联赛」页给球队分配联赛。');
    } else if (f.homeLeague && f.awayLeague && f.homeLeague !== f.awayLeague) {
      let lgTxt = '<b>联赛修正：</b>' + esc(f.homeLeague) + ' vs ' + esc(f.awayLeague) + ' 属跨联赛对阵';
      if (ls.home != null && ls.away != null) {
        lgTxt += '（当前强度 ' + num(ls.home, 2) + ' : ' + num(ls.away, 2) + '）';
      }
      lgTxt += '，进球期望已按强度比 ×' + num(f.leagueRatio, 3) + ' 修正';
      lgTxt += f.leagueDynamic
        ? '。强度按 ' + (f.leagueGames || 0) + ' 场跨联赛比赛动态校准，随数据自动更新。'
        : '。当前用配置中的固定强度。';
      ps.push(lgTxt);
    } else if (f.homeLeague) {
      ps.push('<b>联赛修正：</b>同属' + esc(f.homeLeague) + '，联赛强度自动抵消，预测只由两队实力决定。');
    }

    if (h.games) {
      ps.push('<b>交手记录：</b>此前交手 ' + h.games + ' 次，' + esc(f.home) + ' ' + h.homeWins + ' 胜 ' +
        h.draws + ' 平 ' + h.awayWins + ' 负，场均 ' + num(h.avgHome) + ' : ' + num(h.avgAway) + '。');
    } else {
      ps.push('<b>交手记录：</b>数据源里两队还没有交手记录，历史因素暂不参与判断。');
    }

    const rl = d.reliability;
    if (rl) {
      const cls = 'rl' + (rl.level === 'high' ? ' high' : (rl.level === 'low' ? ' low' : ''));
      ps.push('<b>推理可信度：</b><span class="' + cls + '">' + rl.label + ' · ' + rl.score + ' 分</span>。' +
        '数据 ' + m.dataMatches + ' 场 / ' + m.dataTeams + ' 队，' + esc(f.home) + ' / ' + esc(f.away) +
        ' 分别有 ' + rl.teamGames.home + ' / ' + rl.teamGames.away + ' 场历史样本，参考日 ' + m.refDate +
        '。' + rl.notes.join('。') + '。');
    } else {
      ps.push('<b>数据底气：</b>' + m.dataMatches + ' 场 / ' + m.dataTeams + ' 队样本，参考日 ' + m.refDate +
        (m.dataMatches < 100 ? '；样本偏少，结论波动会大一些' : '；样本充足') +
        (m.homeAwaySplit ? '，已按主客场拆分估计强度' : '') + '。');
    }

    return '<div class="sum-body">' + ps.map((p) => '<p class="sum-p">' + p + '</p>').join('') + '</div>';
  }

  // ---------------------------------------------------------------- 推理因素拆解
  // 每个因素的乘数用条形表示它对 λ 的贡献（对数尺度：×1 居中，越偏越显著）
  function factorBar(v) {
    const x = Math.log(Math.max(Number(v) || 1, 1e-6));
    return { w: Math.round(Math.min(1, Math.abs(x) / 0.6) * 100), up: x >= 0 };
  }

  function factorsBlock(d) {
    const F = d.factors;
    if (!F || !F.home || !F.away) return '<div class="dim">—</div>';
    const side = (key, name) => {
      const s = F[key];
      const rows = [
        ['联赛基准', s.base, '本场联赛平均每队的进球水平'],
        ['进攻实力', s.attack, '该队进攻相对联赛平均的倍数'],
        ['对手防守', s.oppDefense, '对手防守松动程度（越大越好进）'],
        ['主场优势', s.homeAdv, key === 'home' ? '主场加成' : '客场无加成'],
        ['联赛强度', s.league, '跨联赛含金量修正（同联赛为 1）'],
        ['赛前修正', s.adj, '伤停 / 状态等手动因素'],
      ];
      return '<div class="fx-side">' +
        '<div class="fx-head"><span class="fx-team">' + esc(name) + '</span>' +
          '<span class="fx-lam">λ <b>' + num(s.lambda) + '</b></span></div>' +
        rows.map(([k, v, tip]) => {
          const b = factorBar(v);
          return '<div class="fx-row" title="' + esc(tip) + '">' +
            '<span class="fx-k">' + k + '</span>' +
            '<span class="fx-v">×' + num(v, 2) + '</span>' +
            '<span class="fx-track"><i class="' + (b.up ? 'up' : 'down') +
              '" style="width:' + b.w + '%"></i></span>' +
          '</div>';
        }).join('') + '</div>';
    };
    return '<div class="fx-wrap">' + side('home', d.fixture.home) + side('away', d.fixture.away) + '</div>' +
      '<p class="fx-note">把上列乘数依次相乘就是预期进球 λ。条越长说明这个因素对本场影响越大' +
      '（绿 = 放大进球、金 = 压低进球）；赛前修正就是左侧勾选 / 滑块的那些因素。' +
      '想提高准确率，优先补数据、调「赛前修正」，再考虑改模型参数。</p>';
  }

  // ---------------------------------------------------------------- 市场抽水 / 返还率
  // 三项官方赔率齐全时反推返还率：R = 1 / Σ(1/赔率)，去水概率 = (1/赔率) / Σ(1/赔率) = R / 赔率
  function marketRate() {
    const vals = ['home', 'draw', 'away'].map((k) => parseFloat(state.odds['1x2:' + k]));
    if (!vals.every((v) => isFinite(v) && v > 1)) return null;
    const inv = vals.map((v) => 1 / v);
    const sum = inv.reduce((a, b) => a + b, 0);
    if (!(sum > 1e-9)) return null;
    const rate = 1 / sum;
    return { rate: rate, vig: 1 - rate, probs: inv.map((x) => x / sum), odds: vals };
  }

  function payoutFrac() {
    const r = Number(state.payoutRate);
    return isFinite(r) && r > 0 && r <= 100 ? r / 100 : 0.7;
  }

  function fairAttr(fairs) {
    return (Array.isArray(fairs) ? fairs : [fairs])
      .map((f) => (f == null || !isFinite(f) ? '' : Number(f))).join(',');
  }

  // 公平赔率 → 竞彩参考（官方抽水后的典型赔率 = 公平赔率 × 返还率）
  function refText(fairs, prefix) {
    const rr = payoutFrac();
    const list = (Array.isArray(fairs) ? fairs : [fairs])
      .map((f) => (f == null || !isFinite(f) ? '—' : odd(Number(f) * rr)));
    return (prefix || '参考 ') + list.join(' / ');
  }

  // 返还率变化后只更新对应节点，不必重算后端
  function paintRefOdds() {
    $$('.fair-ref').forEach((el) => {
      const vals = String(el.dataset.fair || '').split(',').map((x) => {
        const v = parseFloat(x);
        return isFinite(v) ? v : null;
      });
      if (!vals.some((v) => v != null)) return;
      el.textContent = refText(vals, el.dataset.prefix || '参考 ');
    });
    const out = $('#payoutVigOut');
    if (out) out.textContent = pct(1 - payoutFrac());
    const inp = $('#payoutRate');
    if (inp && document.activeElement !== inp) inp.value = String(state.payoutRate);
    const sync = $('#rateSync');
    const mk = marketRate();
    if (sync) {
      sync.hidden = !mk;
      if (mk) {
        sync.textContent = '套用反推值 ' + pct(mk.rate);
        sync.disabled = false;
      }
    }
  }

  function syncPayoutRate() {
    const mk = marketRate();
    if (!mk) { toast('先填齐主胜 / 平 / 客胜三项官方赔率', true); return; }
    state.payoutRate = Math.min(100, Math.round(mk.rate * 1000) / 10);
    try { localStorage.setItem('footdad.payoutRate', String(state.payoutRate)); } catch (err) { /* 忽略 */ }
    const inp = $('#payoutRate');
    if (inp) inp.value = String(state.payoutRate);
    paintRefOdds();
    toast('竞彩返还率已设为 ' + state.payoutRate + '%（由胜平负三项赔率反推），其它玩法参考赔率同步更新');
  }

  function marketMetaHtml(mk) {
    if (!mk) {
      return '<span class="dim">填齐主胜 / 平 / 客胜三项官方赔率后，自动反推返还率并显示「去水概率」' +
        '（= (1/赔率) ÷ Σ(1/赔率)，把抽水按比例扣掉）；EV 直接用官方赔率算，已经包含抽水。</span>';
    }
    const gaps = ['home', 'draw', 'away'].map((k, i) => {
      const g = ((state.prob[k] == null ? 0 : state.prob[k]) - mk.probs[i]) * 100;
      return (g >= 0 ? '+' : '') + g.toFixed(1);
    });
    return '<span class="rate-pill">市场返还率 <b>' + pct(mk.rate) + '</b></span>' +
      '<span class="rate-pill">抽水 <b>' + pct(mk.vig) + '</b></span>' +
      '<span class="rate-pill">模型−去水概率（主/平/客） <b>' + gaps.join(' / ') + '</b> pp</span>' +
      '<div class="odds-meta-note">去水概率 = (1/赔率) ÷ Σ(1/赔率)，即把抽水按比例扣掉后的市场真实概率；' +
      'EV 仍按官方赔率直接算（p × 赔率 − 1，已含抽水），官方赔率高于公平赔率才是正期望。</div>';
  }

  // ---------------------------------------------------------------- 购入建议
  function adviceRows(d) {
    const o = d.outcomes;
    const mk = marketRate();
    return [['home', '主胜'], ['draw', '平局'], ['away', '客胜']].map((x, i) => {
      const raw = parseFloat(state.odds['1x2:' + x[0]]);
      const p = o[x[0]].p;
      const has = isFinite(raw) && raw > 1;
      const ev = has ? p * raw - 1 : null;
      return { key: x[0], label: x[1], p: p, fair: o[x[0]].fair,
               odds: has ? raw : null, ev: ev, kel: has ? Math.max(0, ev / (raw - 1)) : 0,
               mkt: mk ? mk.probs[i] : null };
    });
  }

  function adviceHtml(d) {
    const v = d.verdict, f = d.fixture;
    const rows = adviceRows(d);
    const mk = marketRate();
    const withOdds = rows.filter((r) => r.odds != null);
    const bets = rows.filter((r) => r.ev != null && r.ev > 0.02).sort((a, b) => b.ev - a.ev);

    let pick;
    if (!withOdds.length) {
      pick = '<span class="dim">还没填市场赔率</span>：把竞彩官方赔率填进「胜平负」表，这里会自动判断价值和注码。' +
        '当前公平赔率 主胜 ' + odd(d.outcomes.home.fair) + ' / 平 ' + odd(d.outcomes.draw.fair) +
        ' / 客胜 ' + odd(d.outcomes.away.fair) + ' 是模型理论值（无抽水）；' +
        '填齐三项还会自动反推返还率、显示去水后市场概率。官方赔率高于公平赔率才是正期望。';
    } else if (bets.length) {
      const stake = Math.max(0.2, Math.min(2, (bets[0].kel * 100) / 4));
      pick = '推荐 <b class="adv-pos">' + bets[0].label + ' @ ' + num(bets[0].odds) + '</b>' +
        '（EV +' + (bets[0].ev * 100).toFixed(1) + '%）· 1/4 凯利 ≈ <b>' + num(stake, 1) + '%</b> 仓位';
    } else {
      pick = '三项期望都不为正，<b>建议观望</b>，等市场赔率变好再进。' +
        (mk ? '（当前返还率 ' + pct(mk.rate) + '、抽水 ' + pct(mk.vig) + '，官方赔率要跑赢抽水才算正期望）' : '');
    }

    const rateLine = mk
      ? '<div class="adv-rate">市场返还率 <b>' + pct(mk.rate) + '</b>（抽水 ' + pct(mk.vig) + '）· 去水后市场概率 ' +
        rows.map((r) => r.label + ' ' + pct(r.mkt)).join(' / ') +
        '<br>模型 − 市场去水：' +
        rows.map((r) => r.label + ' ' + signed((r.p - r.mkt) * 100, 1) + 'pp').join(' / ') +
        '。模型高于去水概率说明比市场更看好这一项；EV 正仍需官方赔率高于公平赔率。</div>'
      : '<div class="adv-rate dim">填齐主胜 / 平 / 客胜三项官方赔率，即可在这里看到市场返还率、抽水比例与去水后概率；' +
        'EV 直接按官方赔率计算，已经包含抽水，填几项都能算。</div>';

    const list = rows.map((r) =>
      '<div class="adv-row' + (r.ev != null && r.ev > 0.02 ? ' is-value' : '') + '">' +
        '<span class="adv-k">' + r.label + '</span>' +
        '<span class="adv-p" title="模型概率' + (r.mkt != null ? '；市场去水概率 ' + pct(r.mkt) : '') + '">' +
          pct(r.p) +
          (r.mkt != null ? '<i class="adv-mp">去水 ' + pct(r.mkt) + '</i>' : '') +
        '</span>' +
        '<span class="adv-fair">公平 ' + odd(r.fair) + '</span>' +
        '<span class="adv-mkt">' + (r.odds != null ? '@' + num(r.odds) : '—') + '</span>' +
        '<span class="adv-ev ' + (r.ev == null ? 'dim' : (r.ev > 0.02 ? 'pos' : r.ev > 0 ? 'mid' : 'neg')) + '">' +
          (r.ev == null ? '—' : (r.ev >= 0 ? '+' : '') + (r.ev * 100).toFixed(1) + '%') + '</span>' +
      '</div>').join('');

    return '<div class="adv-pick">' + pick + '</div>' +
      rateLine +
      '<div class="adv-list">' + list + '</div>' +
      '<p class="adv-note">竞彩让球：推荐 <b>' + esc(f.home) + ' ' + fmtLine(v.hcapPick.line) +
        '</b>（让胜 ' + pct(v.hcapPick.pWin) + ' / 让平 ' + pct(v.hcapPick.pDraw) +
        ' / 让负 ' + pct(v.hcapPick.pLose) + '）。实际让球比推荐线浅，主队方向更有价值；比它深，客队方向更有价值。</p>' +
      '<p class="adv-note">竞彩总进球：最可能 <b>' + String(v.goalPick.k) + ' 球</b>（' +
        pct(v.goalPick.p) + '，公平 ' + odd(v.goalPick.fair) + '）；半全场最可能 <b>' +
        v.halfFullPick.key + '</b>（' + pct(v.halfFullPick.p) + '）。</p>' +
      '<p class="adv-note dim">EV 直接用官方赔率算（p × 赔率 − 1，已包含抽水），为正才有下注价值；' +
      '仓位按 1/4 凯利，单场别超过总资金 2%。模型不含伤停、轮换等即时信息。</p>';
  }

  function adviceBlock(d) {
    return '<div id="adviceBody">' + adviceHtml(d) + '</div>';
  }

  function renderAdvice() {
    const box = $('#adviceBody');
    if (!box || !state.result) return;
    box.innerHTML = adviceHtml(state.result);
  }

  // ---------------------------------------------------------------- 赔率 EV
  function computeEv(key, v) {
    if (!(v > 1)) return null;
    if (key.indexOf('1x2:') !== 0) return null;
    const p = state.prob[key.slice(4)];
    if (p == null) return null;
    const ev = p * v - 1;
    return { ev: ev, kelly: Math.max(0, ev / (v - 1)) };
  }

  // 重画胜平负整张表：EV / 凯利、去水概率、返还率信息与各玩法参考赔率
  function paintOdds() {
    const mk = marketRate();
    const keys = ['home', 'draw', 'away'];
    $$('#view-analysis tr[data-outcome]').forEach((tr) => {
      const key = tr.dataset.outcome;
      const idx = keys.indexOf(key);
      const input = tr.querySelector('.odds-input');
      const evCell = tr.querySelector('.ev-cell');
      const kCell = tr.querySelector('.kelly-cell');
      const mvCell = tr.querySelector('.mv-cell');
      const p = state.prob[key];
      if (mvCell) {
        if (mk && idx >= 0 && p != null) {
          const pm = mk.probs[idx];
          const gap = (p - pm) * 100;
          mvCell.textContent = '去水 ' + pct(pm);
          mvCell.className = 'mv-cell mono ' + (gap > 0 ? 'pos' : '');
          mvCell.title = '市场去水概率 ' + pct(pm) + '（返还率 ' + pct(mk.rate) + '）；模型 ' +
            pct(p) + '，差 ' + (gap >= 0 ? '+' : '') + gap.toFixed(1) + ' 个百分点';
        } else {
          mvCell.textContent = '去水 —';
          mvCell.className = 'mv-cell mono dim';
          mvCell.title = '填齐三项官方赔率后显示扣除抽水后的市场概率';
        }
      }
      if (!evCell) return;
      const raw = input ? parseFloat(input.value) : NaN;
      const res = isFinite(raw) ? computeEv('1x2:' + key, raw) : null;
      if (!res) {
        evCell.textContent = '—';
        evCell.className = 'ev-cell dim';
        evCell.title = '';
        if (kCell) { kCell.textContent = '—'; kCell.className = 'kelly-cell dim'; }
        tr.classList.remove('is-value');
        return;
      }
      const good = res.ev > 0.02;
      evCell.textContent = (res.ev >= 0 ? '+' : '') + (res.ev * 100).toFixed(1) + '%' + (good ? ' ●' : '');
      evCell.className = 'ev-cell mono ' + (res.ev > 0 ? 'pos' : res.ev < 0 ? 'neg' : 'dim');
      evCell.title = '每 1 单位注码的期望收益（按官方赔率算，已含抽水）';
      if (kCell) {
        kCell.textContent = (res.kelly * 100).toFixed(1) + '%';
        kCell.className = 'kelly-cell mono ' + (res.kelly > 0 ? 'strong' : 'dim');
      }
      tr.classList.toggle('is-value', good);
    });
    const box = $('#oddsMeta');
    if (box) box.innerHTML = marketMetaHtml(mk);
    paintRefOdds();
  }

  function restoreOdds() {
    $$('.odds-input').forEach((el) => {
      const v = state.odds[el.dataset.key];
      if (v) el.value = v;
    });
    paintOdds();
  }

  // ---------------------------------------------------------------- 联赛
  function currentTeams() {
    const set = new Set(state.teams || []);
    if (state.result && Array.isArray(state.result.teams)) {
      state.result.teams.forEach((t) => set.add(t));
    }
    const ds = state.datasets.find((d) => d.file === state.params.dataFile);
    if (ds && Array.isArray(ds.teamList)) ds.teamList.forEach((t) => set.add(t));
    state.matches.forEach((m) => { set.add(m.home); set.add(m.away); });
    return Array.from(set).sort((a, b) => a.localeCompare(b, 'zh'));
  }

  async function ensureLeagues(force) {
    if (state.leagues && !force) return;
    const d = await api('/api/leagues');
    const cfg = d.cfg || {};
    state.leagues = {
      leagues: Object.assign({}, cfg.leagues),
      teams: Object.assign({}, cfg.teams),
    };
    state.leagueDefaults = d.defaults || {};
    state.leagueGuess = d.guess || {};
  }

  function leagueTeamCounts() {
    const counts = {};
    currentTeams().forEach((t) => {
      const lg = state.leagues.teams[t];
      if (lg) counts[lg] = (counts[lg] || 0) + 1;
    });
    return counts;
  }

  function renderLeagueTeams() {
    const box = $('#lgTeams');
    if (!box || !state.leagues) return;
    const cfg = state.leagues;
    const teams = currentTeams();
    const lnames = Object.keys(cfg.leagues).sort((a, b) => cfg.leagues[b] - cfg.leagues[a]);
    const assigned = teams.filter((t) => cfg.teams[t]).length;
    const stat = $('#lgStat');
    if (stat) stat.innerHTML = '已分配 <b>' + assigned + '</b> / ' + teams.length + ' 支';
    const gBtn = $('#lgGuess');
    if (gBtn) {
      const nGuess = teams.filter((t) => !cfg.teams[t] && state.leagueGuess[t]).length;
      gBtn.disabled = !nGuess;
      gBtn.textContent = '自动识别未分配球队' + (nGuess ? '（' + nGuess + '）' : '');
    }

    const q = state.lgQuery.trim().toLowerCase();
    const f = state.lgFilter;
    const rows = teams.filter((t) => {
      const lg = cfg.teams[t] || '';
      if (f === '_none_' && lg) return false;
      if (f && f !== '_none_' && lg !== f) return false;
      if (q && t.toLowerCase().indexOf(q) < 0) return false;
      return true;
    }).map((t) => {
      const cur = cfg.teams[t] || '';
      const opts = '<option value="">未分配</option>' + lnames.map((n) =>
        '<option value="' + esc(n) + '"' + (n === cur ? ' selected' : '') + '>' + esc(n) + '</option>').join('');
      return '<div class="lg-team-row">' +
        '<span class="lg-team-name" title="' + esc(t) + '">' + esc(t) + '</span>' +
        '<select class="lg-team-sel" data-team="' + esc(t) + '">' + opts + '</select>' +
      '</div>';
    }).join('');
    box.innerHTML = rows || '<div class="lg-empty">没有匹配的球队</div>';
  }

  async function renderLeagues() {
    const view = $('#view-leagues');
    if (!view) return;
    if (!state.leagues) {
      view.innerHTML = '<div class="skeleton" style="height:220px"></div>';
      try {
        await ensureLeagues();
      } catch (e) {
        view.innerHTML = '<div class="error-box">联赛配置加载失败：' + esc(e.message) + '</div>';
        return;
      }
    }
    const cfg = state.leagues;
    const teams = currentTeams();
    const lnames = Object.keys(cfg.leagues).sort((a, b) => cfg.leagues[b] - cfg.leagues[a]);
    const counts = leagueTeamCounts();
    const guessable = teams.filter((t) => !cfg.teams[t] && state.leagueGuess[t]).length;

    const lgRows = lnames.map((n) =>
      '<div class="lg-row">' +
        '<span class="lg-name">' + esc(n) + '</span>' +
        '<span class="lg-str"><input type="number" class="lg-input" data-lg="' + esc(n) + '" ' +
          'min="0.2" max="2" step="0.01" value="' + Number(cfg.leagues[n]).toFixed(2) + '"></span>' +
        '<span class="lg-cnt">' + (counts[n] || 0) + ' 队</span>' +
        '<button class="lg-del" data-lgdel="' + esc(n) + '" type="button" title="删除「' + esc(n) + '」（其下球队变为未分配）">×</button>' +
      '</div>').join('');

    const filterOpts = '<option value="">全部联赛</option>' +
      '<option value="_none_"' + (state.lgFilter === '_none_' ? ' selected' : '') + '>未分配</option>' +
      lnames.map((n) => '<option value="' + esc(n) + '"' + (state.lgFilter === n ? ' selected' : '') + '>' +
        esc(n) + '</option>').join('');

    view.innerHTML =
      '<section class="card span-12">' +
        '<div class="card-head">' +
          '<div class="card-title"><i></i>联赛含金量</div>' +
          '<span class="card-note">以英超 = 1.00 为基准 · 只影响跨联赛对阵（同联赛对阵自动抵消）</span>' +
        '</div>' +
        '<div class="lg-table">' +
          '<div class="lg-row head"><span>联赛</span><span>强度</span><span>球队</span><span></span></div>' +
          (lgRows || '<div class="lg-empty">还没有联赛，点下面「新建联赛」或「自动识别」</div>') +
        '</div>' +
        '<div class="lg-actions">' +
          '<button class="lg-btn" id="lgAdd" type="button">＋ 新建联赛</button>' +
          '<button class="lg-btn" id="lgGuess" type="button"' + (guessable ? '' : ' disabled') + '>' +
            '自动识别未分配球队' + (guessable ? '（' + guessable + '）' : '') + '</button>' +
          '<button class="lg-btn" id="lgFit" type="button" ' +
            'title="用当前数据里的跨联赛比赛（欧冠/欧联/杯赛等）校准强度：以现实强度为锚，最多上下浮动 10%，填入表格后确认保存">' +
            '按数据校准</button>' +
          '<button class="lg-btn primary" id="lgSave" type="button">保存联赛配置</button>' +
        '</div>' +
        '<label class="lg-auto" title="每次分析都自动用跨联赛比赛校准强度，随数据变化重算；不会改写下面保存的数值">' +
          '<input type="checkbox" id="lgAuto"' + (state.leagueAuto ? ' checked' : '') + '>' +
          '<span>分析时按数据动态校准</span>' +
          '<em>强度随数据自动更新，不改写你保存的数值</em>' +
        '</label>' +
        '<p class="card-note" style="margin:10px 0 0">强度是相对的（0.20 ~ 2.00）：' +
          '英超 1.00、荷甲 0.87 时，英超球队对荷甲球队的进球期望放大 1.15 倍；' +
          '同一联赛内部对阵不受影响。默认值参考现实欧战水平。' +
          '未分配联赛的球队按虚拟强度 0.65 计（时间前向验证已知联赛球队平均占优），' +
          '与已分配球队对阵时同样折算；两队都未分配则自动抵消。' +
          '开启「分析时按数据动态校准」后，每次分析都用跨联赛对阵（含未分配虚拟联赛）自动更新强度' +
          '（以现实值为锚、最多 ±10%，随数据变化重算）；' +
          '也可以点「按数据校准」把结果填进表格，确认后保存为固定值。</p>' +
        (state.leagueFitNote
          ? '<p class="card-note" style="margin:6px 0 0;color:var(--gold)">' + esc(state.leagueFitNote) + '</p>'
          : ''),
      '</section>' +
      '<section class="card span-12">' +
        '<div class="card-head">' +
          '<div class="card-title"><i></i>球队分配</div>' +
          '<span class="card-note" id="lgStat">—</span>' +
        '</div>' +
        '<div class="lg-tools">' +
          '<input class="lg-search" id="lgSearch" type="text" placeholder="搜索球队" autocomplete="off" spellcheck="false" value="' + esc(state.lgQuery) + '">' +
          '<select class="lg-filter" id="lgFilter">' + filterOpts + '</select>' +
        '</div>' +
        '<div class="lg-teams" id="lgTeams"></div>' +
      '</section>';
    renderLeagueTeams();
  }

  function autoAssignLeagues() {
    if (!state.leagues) return;
    const cfg = state.leagues;
    let n = 0;
    currentTeams().forEach((t) => {
      if (cfg.teams[t]) return;
      const g = state.leagueGuess[t];
      if (!g) return;
      if (!cfg.leagues[g]) cfg.leagues[g] = state.leagueDefaults[g] || 0.8;
      cfg.teams[t] = g;
      n += 1;
    });
    if (!n) { toast('没有可自动识别的球队（已全部分配或不在内置词典里）', true); return; }
    renderLeagues();
    toast('已识别 ' + n + ' 支球队，确认后点「保存联赛配置」');
  }

  function addLeague() {
    if (!state.leagues) return;
    const name = (window.prompt('新联赛名称（如：荷甲、德乙）') || '').trim().slice(0, 20);
    if (!name) return;
    if (state.leagues.leagues[name] != null) { toast('「' + name + '」已经存在', true); return; }
    state.leagues.leagues[name] = state.leagueDefaults[name] != null ? state.leagueDefaults[name] : 0.8;
    renderLeagues();
  }

  function removeLeague(name) {
    if (!state.leagues || !name) return;
    const cnt = leagueTeamCounts()[name] || 0;
    if (!window.confirm('删除联赛「' + name + '」？' +
        (cnt ? '\n其下 ' + cnt + ' 支球队会变为未分配（比赛数据不受影响）。' : ''))) return;
    delete state.leagues.leagues[name];
    Object.keys(state.leagues.teams).forEach((t) => {
      if (state.leagues.teams[t] === name) delete state.leagues.teams[t];
    });
    renderLeagues();
  }

  async function saveLeagues() {
    if (!state.leagues) return;
    const btn = $('#lgSave');
    if (btn && btn.disabled) return;
    if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
    try {
      const r = await api('/api/leagues/save', {
        leagues: state.leagues.leagues,
        teams: state.leagues.teams,
      });
      state.leagues = { leagues: r.leagues || {}, teams: r.teams || {} };
      toast('联赛配置已保存，模型已按新强度重算');
      runAnalysis();
      renderLeagues();
    } catch (e) {
      toast('保存失败：' + e.message, true);
      if (btn) { btn.disabled = false; btn.textContent = '保存联赛配置'; }
    }
  }

  async function fitLeagues() {
    if (!state.leagues) return;
    const btn = $('#lgFit');
    if (btn && btn.disabled) return;
    if (btn) { btn.disabled = true; btn.textContent = '校准中…'; }
    try {
      const r = await api('/api/leagues/fit', {
        dataFile: state.params.dataFile,
        halfLife: state.params.halfLife,
        ridge: state.params.ridge,
        leagues: state.leagues.leagues,
        teams: state.leagues.teams,
        matches: state.params.dataFile === MANUAL_KEY ? state.matches : undefined,
      });
      (r.report || []).forEach((x) => {
        if (state.leagues.leagues[x.name] != null) state.leagues.leagues[x.name] = x.strength;
      });
      state.leagueFitNote = '上次校准：按 ' + r.games + ' 场跨联赛比赛 · ' +
        (r.report || []).map((x) => x.name + ' ' + x.games + ' 场').join(' / ') +
        ' · 确认后点「保存联赛配置」生效';
      renderLeagues();
      toast('已按 ' + r.games + ' 场跨联赛比赛校准 ' + r.leagues + ' 个联赛强度');
    } catch (e) {
      toast('校准失败：' + e.message, true);
      if (btn) { btn.disabled = false; btn.textContent = '按数据校准'; }
    }
  }

  // ---------------------------------------------------------------- 实力榜
  // 主客场差异：主/客各乘多少（进攻越大越好，失球越小越好）
  function splitText(r) {
    const ha = r.splitAttack || 1, hd = r.splitDefense || 1;
    return '主场：进攻 ×' + ha.toFixed(2) + '、失球 ×' + hd.toFixed(2) +
      '\n客场：进攻 ×' + (1 / ha).toFixed(2) + '、失球 ×' + (1 / hd).toFixed(2);
  }

  function splitTag(r) {
    if (r.splitAttack == null && r.splitDefense == null) return '';
    const v = Math.log(r.splitAttack || 1) + Math.log(r.splitDefense || 1);
    if (Math.abs(v) < 0.08) return '';
    return '<span class="tag-split">' + (v > 0 ? '主强' : '客强') + '</span>';
  }

  // 实力榜可排序列；desc=true 表示数值越大越靠前
  const RANK_COLS = [
    { key: 'games', label: '场次', cls: 'num games', desc: true },
    { key: 'attack', label: '进攻', cls: 'num', desc: true },
    { key: 'defense', label: '防守', cls: 'num', desc: false },
    { key: 'overall', label: '综合', cls: 'num', desc: true },
    { key: 'crossOverall', label: '跨联综合', cls: 'num cross', desc: true },
    { key: 'refOverall', label: '参考综合', cls: 'num ref', desc: true },
  ];

  function rankValue(r, key) {
    const v = key === 'games' ? r.games : r[key];
    return v == null || !isFinite(v) ? null : Number(v);
  }

  function rankSorted(rank) {
    const s = state.rankSort;
    return (rank || []).slice().sort((a, b) => {
      const va = rankValue(a, s.key);
      const vb = rankValue(b, s.key);
      if (va == null && vb == null) return 0;
      if (va == null) return 1;
      if (vb == null) return -1;
      const d = s.desc ? vb - va : va - vb;
      return d || (b.overall - a.overall);
    });
  }

  function rankMatches(list) {
    if (state.rankLeague) list = list.filter((r) => r.league === state.rankLeague);
    const q = state.rankQuery.trim();
    if (!q) return list.map((r) => ({ r: r, sc: 0 }));
    const hits = [];
    list.forEach((r) => {
      const sc = matchScore(r.team, q);
      if (sc > 0) hits.push({ r: r, sc: sc });
    });
    hits.sort((a, b) => b.sc - a.sc);      // 匹配度高的在前，同分保持当前排序
    return hits;
  }

  function rankRowHtml(r, i, withSplit, max) {
    const q = state.rankQuery.trim();
    return '<div class="rank-row clickable' + (i === 0 ? ' top1' : '') +
      '" data-team="' + esc(r.team) + '" title="点击查看 ' + esc(r.team) + ' 的详细数据">' +
      '<span class="no">' + String(i + 1).padStart(2, '0') + '</span>' +
      '<span class="tm"' + (withSplit ? ' title="' + splitText(r) + '"' : '') + '>' +
        (q ? markMatch(r.team, q) : tbadge(r.team, 'xs') + esc(r.team)) +
        (r.league ? '<span class="tag-league">' + esc(r.league) + '</span>' : '') +
        (withSplit ? splitTag(r) : '') +
        '<i style="width:' + Math.max(4, (r.overall / max) * 70).toFixed(0) + 'px"></i></span>' +
      '<span class="num games">' + r.games + '</span>' +
      '<span class="num">' + num(r.attack) + '</span>' +
      '<span class="num">' + num(r.defense) + '</span>' +
      '<span class="num" style="color:var(--green-2)">' + num(r.overall) + '</span>' +
      '<span class="num cross' + (r.crossOverall != null ? '' : ' miss-lg') + '" title="' + (r.crossOverall != null
        ? '综合 ' + num(r.overall) + ' × ' + esc(r.league || '') + '强度 ×' + num(r.strength, 3) + '（跨联赛对比口径）'
        : '未分配联赛，无跨联赛折算；在球队卡里分配联赛后自动生效') + '">' +
        (r.crossOverall != null ? num(r.crossOverall) : '—') + '</span>' +
      '<span class="num ref" title="参考综合 = 综合 ' + num(r.overall) +
        ' × 赛程含金量 ' + num(r.sos, 2) + ' × 样本可信度 ' + num(r.trust, 2) +
        '（含金量 = 对手联赛强度均值，未分配联赛对手按虚拟强度 0.65 计；可信度 = 场次 ÷ (场次 + 6)。' +
        '对低级别对手刷出的高指数与场次很少的小样本都会在这个口径下被压低）">' +
        num(r.refOverall) + '</span>' +
    '</div>';
  }

  function renderRankRows() {
    const box = $('#rankList');
    if (!box || !state.result) return;
    const all = state.result.rank || [];
    const meta = state.result.meta;
    const withSplit = !!(meta && meta.homeAwaySplit);
    const max = all.reduce((m, r) => Math.max(m, r.overall || 0), 1);
    const list = rankSorted(all);
    // 全局序号：搜索过滤后行号仍是真实名次（优先用后端权威 rankNo），而不是从 01 重新编号
    const noOf = {};
    list.forEach((r, i) => { noOf[r.team] = r.rankNo || i + 1; });
    const hits = rankMatches(list);
    const q = state.rankQuery.trim();
    box.innerHTML = hits.length
      ? hits.map((h) => rankRowHtml(h.r, (noOf[h.r.team] || 1) - 1, withSplit, max)).join('')
      : '<div class="rank-empty">没有找到「' + esc(q) + '」' +
        '<button class="rank-clear" type="button" data-clear="1">清除搜索</button></div>';
    const status = $('#rankStatus');
    if (status) {
      const lg = state.rankLeague ? esc(state.rankLeague) + ' · ' : '';
      status.innerHTML = q
        ? lg + '匹配 <b>' + hits.length + '</b> / ' + list.length + ' 支'
        : lg + '共 ' + list.length + ' 支 · 点球队看详情';
    }
  }

  function renderRank(rank, meta) {
    const withSplit = !!(meta && meta.homeAwaySplit);
    const s = state.rankSort;
    const cur = RANK_COLS.find((c) => c.key === s.key) || RANK_COLS[RANK_COLS.length - 1];
    const leagues = Array.from(new Set((rank || []).map((r) => r.league).filter(Boolean)))
      .sort((a, b) => a.localeCompare(b, 'zh'));
    if (state.rankLeague && leagues.indexOf(state.rankLeague) < 0) state.rankLeague = '';
    const leagueSel = leagues.length
      ? '<select class="rank-lg" id="rankLeague" title="按联赛筛选">' +
          '<option value="">全部联赛</option>' +
          leagues.map((n) => '<option value="' + esc(n) + '"' +
            (n === state.rankLeague ? ' selected' : '') + '>' + esc(n) + '</option>').join('') +
        '</select>'
      : '';
    const head = RANK_COLS.map((c) => {
      const on = c.key === s.key;
      return '<button class="' + c.cls + ' sort-h' + (on ? ' is-on' : '') +
        '" data-sort="' + c.key + '" title="按' + c.label + '排序">' + c.label +
        (on ? '<i class="arrow">' + (s.desc ? '↓' : '↑') + '</i>' : '') + '</button>';
    }).join('');

    const tip = s.key === 'defense'
      ? '<p class="card-note" style="margin:12px 0 0">防守指数 = 失球 ÷ 联赛平均，小于 1 表示比平均更难丢球，从小到大就是防守最好 → 最差。</p>'
      : s.key === 'crossOverall'
        ? '<p class="card-note" style="margin:12px 0 0">跨联综合 = 综合 × 该队所在联赛的强度（英超 = 1.00 基准；开启动态校准时用校准后的值）。用于跨联赛对比；「—」表示未分配联赛，不参与这个口径的排序。</p>'
        : s.key === 'refOverall'
          ? '<p class="card-note" style="margin:12px 0 0">参考综合 = 综合 × 赛程含金量 × 样本可信度，默认排序用它。含金量 = 对手联赛强度均值（未分配联赛对手按虚拟强度 0.65 计）；可信度 = 场次 ÷ (场次 + 6)。杯赛里对低级别队刷出的大胜、以及只有一两场比赛的小样本，都不会再把球队顶到前面。</p>'
          : '';

    $('#view-rank').innerHTML =
      '<section class="card span-12">' +
        '<div class="card-head">' +
          '<div class="card-title"><i></i>模型实力榜</div>' +
          '<span class="card-note">按 <b style="color:var(--text)">' + cur.label + '</b> ' +
            (s.desc ? '从高到低' : '从低到高') + ' · 点表头切换 · 点球队打开球队卡（可改名 / 分配联赛）' +
            (withSplit ? ' · 悬停队名看主客场差异' : '') + '</span>' +
        '</div>' +
        '<div class="rank-tools">' +
          '<label class="rank-search">' +
            '<svg viewBox="0 0 16 16" aria-hidden="true">' +
              '<circle cx="6.8" cy="6.8" r="4.3"></circle>' +
              '<path d="M10.1 10.1 14 14"></path></svg>' +
            '<input id="rankSearch" type="text" placeholder="搜索球队，回车打开详情" ' +
              'autocomplete="off" spellcheck="false" value="' + esc(state.rankQuery) + '">' +
          '</label>' +
          leagueSel +
          '<span class="rank-status" id="rankStatus"></span>' +
        '</div>' +
        '<div class="rank-row head">' +
          '<span>#</span><span>球队</span>' + head +
        '</div>' +
        '<div class="rank-list" id="rankList"></div>' +
        tip +
      '</section>';
    renderRankRows();
  }

  // ---------------------------------------------------------------- 联赛排名
  // 按真实比分统计的积分榜；与「实力榜」不同：那个是模型指数推测的强弱
  function standingsForm(form) {
    if (!form || !form.length) return '<span class="dim">—</span>';
    return form.map((g) =>
      '<span class="rf-chip ' + g.res + '" title="' + esc(g.date) + ' · ' + g.venue +
        '场对阵 ' + esc(g.opp) + ' · ' + esc(g.score) + '">' +
        { W: '胜', D: '平', L: '负' }[g.res] + '</span>').join('');
  }

  function standingsRowHtml(r) {
    const medal = r.rank <= 3 ? ' st-' + r.rank : '';
    const cross = r.cross
      ? '<span class="st-cross" title="跨联赛对阵（欧冠/欧联/杯赛等）' + r.cross +
        ' 场：不计入联赛积分，但多线作战会带来体能负担">欧战 ' + r.cross + '</span>'
      : '';
    return '<tr>' +
      '<td class="mono st-rank' + medal + '">' + r.rank + '</td>' +
      '<td class="strong">' + tbadge(r.team, 'xs') +
        '<span class="team-link" data-open-team="' + esc(r.team) +
        '" title="点击查看 ' + esc(r.team) + ' 的球队卡">' + esc(r.team) + '</span>' + cross + '</td>' +
      '<td class="mono">' + r.played + '</td>' +
      '<td class="mono">' + r.w + '</td>' +
      '<td class="mono">' + r.d + '</td>' +
      '<td class="mono">' + r.l + '</td>' +
      '<td class="mono">' + r.gf + '</td>' +
      '<td class="mono">' + r.ga + '</td>' +
      '<td class="mono ' + (r.gd > 0 ? 'pos' : r.gd < 0 ? 'neg' : 'dim') + '">' +
        (r.gd > 0 ? '+' : '') + r.gd + '</td>' +
      '<td class="mono st-pts">' + r.pts + '</td>' +
      '<td class="mono dim">' + num(r.ppg, 2) + '</td>' +
      '<td class="mono dim" title="截至数据最新日期的近 30 天全部比赛（含欧战/杯赛），反映赛程密度">' +
        (r.last30 != null ? r.last30 : '—') + '</td>' +
      '<td class="st-form">' + standingsForm(r.form) + '</td>' +
    '</tr>';
  }

  function renderStandingsView() {
    const box = $('#view-standings');
    const r = state.standings;
    if (!box || !r) return;
    const tables = r.tables || [];
    if (!tables.length) {
      box.innerHTML = card('联赛积分榜', '按真实比分统计',
        '<div class="empty"><span class="big">▤</span><div>还没有可统计的联赛</div>' +
        '<div style="font-size:12px;max-width:520px;line-height:1.9">积分榜只统计「两队同属一个联赛」的比赛。' +
        '到「联赛」标签页给球队分配联赛（可用「按词典推荐」自动归位），回来后这里会自动生成。</div></div>');
      return;
    }
    if (!tables.some((t) => t.league === state.standingsLeague)) {
      state.standingsLeague = tables[0].league;
    }
    const cur = tables.find((t) => t.league === state.standingsLeague) || tables[0];
    const sel = '<select class="rank-lg" id="stLeague" title="选择联赛">' +
      tables.map((t) => '<option value="' + esc(t.league) + '"' +
        (t.league === cur.league ? ' selected' : '') + '>' + esc(t.league) + '</option>').join('') +
      '</select>';
    const pills = '<span class="pill">' + cur.teams.length + ' 队 · ' + cur.games + ' 场</span>' +
      '<span class="pill">场均 <b>' + num(cur.games ? cur.goals / cur.games : 0, 2) + '</b> 球</span>' +
      (cur.strength != null
        ? '<span class="pill gold" title="联赛含金量（英超 = 1.00 基准），用于跨联赛对阵的强度折算">含金量 ' +
          num(cur.strength, 2) + '</span>'
        : '');
    const sortKey = state.stSort === 'ppg' ? 'ppg' : 'pts';
    const sortBtns = '<span class="st-sorts">' +
      [['pts', '按积分'], ['ppg', '按场均']].map((x) =>
        '<button class="st-sort' + (sortKey === x[0] ? ' is-on' : '') +
        '" type="button" data-st-sort="' + x[0] + '" title="' +
        (x[0] === 'pts' ? '标准积分排序（积分 → 净胜球 → 进球）'
          : '按场均积分排：场次不齐时更公平') + '">' + x[1] + '</button>').join('') +
      '</span>';
    const rows = cur.teams.slice().sort((a, b) => (sortKey === 'ppg'
      ? (b.ppg - a.ppg || b.pts - a.pts || b.gd - a.gd)
      : (b.pts - a.pts || b.gd - a.gd || b.gf - a.gf)));
    const note = '只统计同一联赛内部的比赛；跨联赛对阵（欧战 / 杯赛 / 友谊等）' +
      (r.excluded ? '<b>' + r.excluded + '</b> 场未计入积分' : '未计入积分') +
      '。每队的「欧战 N」标签 = 跨赛场次（多线作战负担，不计积分）；「近 30 天」= 截至 ' +
      esc(cur.refDate || '数据末') + ' 的全部比赛数（含欧战）。场次不齐时点「按场均」排序更公平' +
      (r.unassignedTeams ? '；另有 <b>' + r.unassignedTeams + '</b> 支未分配联赛的球队不在榜上' : '') +
      '。点队名可打开球队卡。';
    box.innerHTML =
      '<section class="card span-12">' +
        '<div class="card-head">' +
          '<div class="card-title"><i></i>' + esc(cur.league) + ' 积分榜</div>' +
          '<span class="card-note">按真实比分统计 · 数据 ' + r.total + ' 场</span>' +
        '</div>' +
        '<div class="rank-tools">' + sel + pills + sortBtns +
          '<span class="rank-status">共 ' + tables.length + ' 个联赛</span>' +
          '<button class="rf-btn st-refresh" type="button" data-act="st-refresh">刷新</button>' +
        '</div>' +
        '<div class="table-wrap st-wrap"><table class="data st-table">' +
          '<thead><tr>' +
            '<th title="联赛积分排名（标准口径：积分→净胜球→进球），不随排序按钮变化">#</th>' +
            '<th>球队</th><th>场次</th><th>胜</th><th>平</th><th>负</th>' +
            '<th>进球</th><th>失球</th><th>净胜</th><th>积分</th><th>场均</th>' +
            '<th>近30天</th><th>近 5 场</th>' +
          '</tr></thead>' +
          '<tbody>' + rows.map(standingsRowHtml).join('') + '</tbody>' +
        '</table></div>' +
        '<p class="card-note" style="margin:12px 0 0">' + note + '</p>' +
      '</section>';
  }

  async function renderStandings() {
    const box = $('#view-standings');
    if (!box) return;
    box.innerHTML = '<div class="empty"><span class="big">◌</span><div>正在按真实比分统计各联赛积分榜…</div></div>';
    try {
      const r = await api('/api/standings', payload());
      state.standings = r;
      renderStandingsView();
    } catch (e) {
      box.innerHTML = '<div class="error-box">积分榜统计失败：' + esc(e.message) + '</div>';
    }
  }

  // ---------------------------------------------------------------- 首页
  const PL_STATS = [['goals', '进球'], ['goal_assist', '助攻'], ['rating', '场均评分']];

  function homeHeroCard() {
    const m = state.result && state.result.meta;
    const pills = m
      ? '<span class="pill green">● 模型就绪</span>' +
        '<span class="pill">样本 <b>' + m.nMatches + '</b> 场 · <b>' + m.nTeams + '</b> 队</span>'
      : '<span class="pill">正在连接后端…</span>';
    return '<section class="card home-hero span-12" id="homeHero">' +
      '<div class="hh-top">' +
        '<div class="hh-title-wrap">' +
          '<div class="hh-title">搜索球队对阵</div>' +
          '<div class="hh-sub">选好主客队直接出结果 · 胜平负 / 让球 / 总进球 / 半全场 / 比分矩阵</div>' +
        '</div>' +
        '<div class="hh-pills">' + pills + '</div>' +
      '</div>' +
      '<div class="hh-form">' +
        '<div class="hh-pick"><span class="hh-lab">主队</span>' +
          '<input class="text-input hh-input" id="hhHome" list="teamOptions" autocomplete="off" ' +
            'spellcheck="false" placeholder="搜球队，如 曼城" value="' + esc(state.params.home || '') + '"></div>' +
        '<button class="swap-btn hh-swap" id="hhSwap" type="button" title="交换主客">⇄</button>' +
        '<div class="hh-pick"><span class="hh-lab">客队</span>' +
          '<input class="text-input hh-input" id="hhAway" list="teamOptions" autocomplete="off" ' +
            'spellcheck="false" placeholder="搜球队，如 阿森纳" value="' + esc(state.params.away || '') + '"></div>' +
        '<button class="hh-go" id="hhGo" type="button">开始分析 →</button>' +
      '</div>' +
      '<div class="hh-quick" id="hhQuick"></div>' +
    '</section>';
  }

  // 首页「结论速览」：当前对阵的最佳玩法一屏看全，复制后可直接分享
  function quickPicksCard() {
    const d = state.result;
    if (!d || !d.verdict || !d.outcomes) return '';
    const v = d.verdict;
    const o = d.outcomes;
    const f = d.fixture;
    const ocMap = { home: ['主胜', o.home], draw: ['平局', o.draw], away: ['客胜', o.away] };
    const oc = ocMap[v.lean.key] || ocMap.home;
    const hp = v.hcapPick;
    const hc = [['让胜', hp.pWin], ['让平', hp.pDraw], ['让负', hp.pLose]]
      .sort((a, b) => b[1] - a[1])[0];
    const top3 = (d.scores || []).slice(0, 3).map((s) => s.score).join(' / ');
    const rel = d.reliability || {};
    const item = (k, val, sub) => '<div class="qp-item"><span class="qp-k">' + k + '</span>' +
      '<span class="qp-v">' + val + '</span>' +
      (sub ? '<span class="qp-sub">' + sub + '</span>' : '') + '</div>';
    const bp = d.btts && d.btts.p != null ? d.btts.p : null;
    return '<section class="card span-12" id="homeQuickPicks">' +
      '<div class="card-head"><div class="card-title"><i></i>结论速览</div>' +
        '<span class="card-note">当前对阵 · 复制后可直接发微信</span></div>' +
      '<div class="qp-wrap">' +
        '<div class="qp-top"><b>' + tbadge(f.home, 'xs') + esc(f.home) + '</b><i>vs</i><b>' +
          tbadge(f.away, 'xs') + esc(f.away) + '</b>' +
          '<span class="pill ' + (rel.level === 'high' ? 'green' : '') + '">可靠度 ' +
            esc(rel.label || '—') + (rel.score != null ? ' · ' + rel.score : '') + '</span></div>' +
        '<div class="qp-items">' +
          item('胜平负', esc(oc[0]) + ' ' + pct(oc[1].p),
            oc[1].fair != null ? '公平赔率 ' + num(oc[1].fair) : '') +
          item('让球', esc(f.home) + ' ' + fmtLine(hp.line) + ' ' + hc[0], pct(hc[1])) +
          item('比分', esc(v.topScore), 'Top3：' + esc(top3)) +
          item('总进球', esc(v.goalPick.k) + ' 球', pct(v.goalPick.p)) +
          item('半全场', esc(v.halfFullPick.key), pct(v.halfFullPick.p)) +
          (bp == null ? '' : item('双方均进球', bp >= 0.5 ? '是' : '否',
            pct(bp >= 0.5 ? bp : 1 - bp))) +
        '</div>' +
        '<div class="qp-act">' +
          '<button class="rf-btn" type="button" data-act="qp-copy">复制速览</button>' +
          '<button class="rf-btn" type="button" data-act="qp-goto">看详细分析 →</button>' +
        '</div>' +
      '</div>' +
    '</section>';
  }

  function fallbackCopy(txt, done) {
    const ta = document.createElement('textarea');
    ta.value = txt;
    ta.style.cssText = 'position:fixed;opacity:0';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); done(); } catch (e) { toast('复制失败，请手动复制', true); }
    document.body.removeChild(ta);
  }

  function copyQuickPicks() {
    const d = state.result;
    if (!d || !d.verdict || !d.outcomes) { toast('先运行一次分析', true); return; }
    const v = d.verdict;
    const o = d.outcomes;
    const f = d.fixture;
    const ocMap = { home: ['主胜', o.home], draw: ['平局', o.draw], away: ['客胜', o.away] };
    const oc = ocMap[v.lean.key] || ocMap.home;
    const hp = v.hcapPick;
    const hc = [['让胜', hp.pWin], ['让平', hp.pDraw], ['让负', hp.pLose]]
      .sort((a, b) => b[1] - a[1])[0];
    const top3 = (d.scores || []).slice(0, 3)
      .map((s) => s.score + '（' + pct(s.p) + '）').join(' / ');
    const rel = d.reliability || {};
    const bp = d.btts && d.btts.p != null ? d.btts.p : null;
    const txt = [
      '【' + f.home + ' vs ' + f.away + '】模型速览',
      '胜平负：' + oc[0] + ' ' + pct(oc[1].p) + '（公平 ' + num(oc[1].fair) + '）',
      '让球：' + f.home + ' ' + fmtLine(hp.line) + ' ' + hc[0] + ' ' + pct(hc[1]),
      '比分：' + v.topScore + '｜Top3 ' + top3,
      '总进球：' + v.goalPick.k + ' 球（' + pct(v.goalPick.p) + '）',
      '半全场：' + v.halfFullPick.key + '（' + pct(v.halfFullPick.p) + '）',
      bp == null ? '' : '双方均进球：' + (bp >= 0.5 ? '是 ' : '否 ') + pct(bp >= 0.5 ? bp : 1 - bp),
      '可靠度：' + (rel.label || '—') + (rel.score != null ? '（' + rel.score + '）' : '') +
        ' · Dixon-Coles 模型，仅供参考',
    ].filter(Boolean).join('\n');
    const done = () => toast('已复制，可直接粘贴到微信');
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).then(done, () => fallbackCopy(txt, done));
    } else {
      fallbackCopy(txt, done);
    }
  }

  function fxRowHtml(m) {
    const can = (state.teams || []).indexOf(m.home) >= 0 &&
      (state.teams || []).indexOf(m.away) >= 0;
    const score = String(m.score || '').trim();
    const editing = state.fxEdit && state.fxEdit === m.id;
    let scoreHtml;
    if (editing) {
      const parts = score ? score.split('-') : ['', ''];
      scoreHtml = '<span class="fx-score is-edit">' +
        '<input class="fx-sc-in" type="number" min="0" max="30" id="fxScH" ' +
          'value="' + esc(parts[0] || '') + '" placeholder="' + esc(m.home) + '">' +
        '<i>:</i>' +
        '<input class="fx-sc-in" type="number" min="0" max="30" id="fxScA" ' +
          'value="' + esc(parts[1] || '') + '" placeholder="' + esc(m.away) + '">' +
        '<button class="fx-sc-save" type="button" data-act="fx-score-save" data-id="' +
          esc(m.id || '') + '">保存</button>' +
      '</span>';
    } else if (score) {
      scoreHtml = '<button class="fx-sc-chip is-done" type="button" data-act="fx-score-edit" ' +
        'data-id="' + esc(m.id || '') + '" title="已录入赛果，点击修改">' +
        esc(score.replace('-', ' : ')) + '</button>';
    } else {
      scoreHtml = '<button class="fx-sc-chip" type="button" data-act="fx-score-edit" ' +
        'data-id="' + esc(m.id || '') + '" title="赛后在这里录比分，自动记进数据库">录比分</button>';
    }
    return '<div class="fx-row' + (score ? ' is-done' : '') + '">' +
      '<div class="fx-when"><b>' + esc(m.time || '待定') + '</b>' +
        '<span>' + esc(m.league || '—') + '</span></div>' +
      '<div class="fx-teams"><b>' + tbadge(m.home, 'xs') + esc(m.home) + '</b><i>vs</i><b>' +
        tbadge(m.away, 'xs') + esc(m.away) + '</b>' +
        (m.note ? '<em>' + esc(m.note) + '</em>' : '') + '</div>' +
      scoreHtml +
      '<button class="fx-go' + (can ? '' : ' is-off') + '" type="button" data-act="fx-analyze"' +
        ' data-h="' + esc(m.home) + '" data-a="' + esc(m.away) + '" data-lg="' + esc(m.league || '') + '"' +
        (can ? '' : ' disabled') + ' title="' +
        (can ? '用模型分析这场' : '数据库里没有这两支球队') + '">分析</button>' +
      '<button class="fx-del" type="button" data-act="fx-del" data-id="' + esc(m.id || '') +
        '" title="删除这场对阵">×</button>' +
    '</div>';
  }

  function paintHomeFx() {
    const box = $('#homeFxBox');
    if (!box) return;
    const d = state.homeFx;
    if (!d) {
      box.innerHTML = state.homeFxPhase === 'loading'
        ? '<div class="home-load"><span class="spinner"></span>正在读取对阵表…</div>'
        : '<div class="home-load err">' + esc(state.homeFxError || '对阵表读取失败') +
          ' <button class="rf-btn" type="button" data-act="fx-refetch">重试</button></div>';
      return;
    }
    const days = d.days || [];
    const total = days.reduce((n, x) => n + (x.matches || []).length, 0);
    if (!total) {
      box.innerHTML = '<div class="home-load">还没有录入对阵 —— 在下面「录入对阵」里填好主客队保存，' +
        '就会按日期出现在这里。</div>';
      return;
    }
    const toolbar = '<div class="fx-toolbar">' +
      '<span class="pill">共 <b>' + total + '</b> 场</span>' +
      '<span class="pill">全部手动录入</span>' +
    '</div>';
    const body = days.map((day) => {
      const rows = (day.matches || []).map(fxRowHtml).join('');
      return '<div class="fx-day' + (day.past ? ' is-past' : '') + '">' +
        '<div class="fx-day-head"><b>' + esc(day.label) + '</b>' +
          '<span>' + esc(String(day.date).slice(5)) + ' ' + esc(day.weekday) + '</span>' +
          '<i>' + (day.matches || []).length + ' 场</i></div>' +
        '<div class="fx-rows">' + rows + '</div>' +
      '</div>';
    }).join('');
    box.innerHTML = toolbar + body;
    if (state.fxEdit) {
      const inp = $('#fxScH');
      if (inp) inp.focus();
    }
  }

  function paintHomeQuick() {
    const box = $('#hhQuick');
    if (!box) return;
    const picks = [];
    ((state.homeFx || {}).days || []).forEach((d) => {
      if (d.past) return;
      (d.matches || []).forEach((m) => picks.push(m));
    });
    const ok = picks.filter((m) =>
      (state.teams || []).indexOf(m.home) >= 0 &&
      (state.teams || []).indexOf(m.away) >= 0).slice(0, 5);
    if (!ok.length) { box.innerHTML = ''; return; }
    box.innerHTML = '<span class="hh-quick-lab">快速分析</span>' + ok.map((m) =>
      '<button class="hh-chip" type="button" data-act="fx-analyze" data-h="' + esc(m.home) +
        '" data-a="' + esc(m.away) + '" data-lg="' + esc(m.league || '') + '">' + esc(m.home) + ' <i>vs</i> ' + esc(m.away) + '</button>'
    ).join('');
  }

  function paintHomeSt() {
    const box = $('#homeStBox');
    if (!box) return;
    const r = state.homeSt;
    if (!r) {
      if (state.homeStPhase === 'loading') {
        box.innerHTML = '<div class="home-load small">正在按真实比分统计…</div>';
      } else if (state.homeStError) {
        box.innerHTML = '<div class="home-load small err">首页积分榜读取失败：' + esc(state.homeStError) +
          ' <button class="rf-btn" type="button" data-act="st-refetch">重试</button></div>';
      } else {
        box.innerHTML = '<div class="home-load small">正在按真实比分统计…</div>';
      }
      return;
    }
    const tables = r.tables || [];
    if (!tables.length) {
      box.innerHTML = '<div class="home-load small">还没有可统计的联赛。到「联赛」页给球队分配联赛后自动生成。</div>';
      return;
    }
    if (!tables.some((t) => t.league === state.homeStLeague)) {
      state.homeStLeague = tables[0].league;
    }
    const cur = tables.find((t) => t.league === state.homeStLeague) || tables[0];
    const rows = cur.teams.slice()
      .sort((a, b) => (b.pts - a.pts || b.gd - a.gd || b.gf - a.gf))
      .slice(0, 6);
    const sel = '<select class="rank-lg" id="homeStLeague" title="选择联赛">' +
      tables.map((t) => '<option value="' + esc(t.league) + '"' +
        (t.league === cur.league ? ' selected' : '') + '>' + esc(t.league) + '</option>').join('') +
      '</select>';
    const tr = rows.map((x, i) => '<tr>' +
      '<td class="mono">' + (i + 1) + '</td>' +
      '<td class="strong">' + tbadge(x.team, 'xs') + ' ' + esc(x.team) + '</td>' +
      '<td class="mono">' + x.played + '</td>' +
      '<td class="mono dim">' + x.w + '-' + x.d + '-' + x.l + '</td>' +
      '<td class="mono ' + (x.gd > 0 ? 'pos' : x.gd < 0 ? 'neg' : 'dim') + '">' +
        (x.gd > 0 ? '+' : '') + x.gd + '</td>' +
      '<td class="mono st-pts">' + x.pts + '</td>' +
    '</tr>').join('');
    box.innerHTML = '<div class="rank-tools">' + sel +
      '<span class="pill">' + cur.teams.length + ' 队 · ' + cur.games + ' 场</span>' +
      '<button class="rf-btn" type="button" data-act="go-standings">查看完整 →</button></div>' +
      '<div class="table-wrap"><table class="data home-st-table"><thead><tr>' +
        '<th>#</th><th>球队</th><th>场</th><th>胜平负</th><th>净胜</th><th>积分</th>' +
      '</tr></thead><tbody>' + tr + '</tbody></table></div>';
  }

  function plValue(k, v) {
    if (v == null) return '—';
    return k === 'rating' ? Number(v).toFixed(2) : String(v);
  }

  function paintHomePl() {
    const box = $('#homePlBox');
    if (!box) return;
    const p = state.players || {};
    const data = p.data;
    const st = p.status || {};
    if (!data) {
      const err = state.playersError || st.lastError;
      if (state.playersPhase === 'loading') {
        box.innerHTML = '<div class="home-load"><span class="spinner"></span>正在读取球员数据…</div>';
      } else if (st.busy) {
        box.innerHTML = '<div class="home-load"><span class="spinner"></span>球员数据首次抓取中…（约 1 分钟，完成后自动出现）</div>';
      } else if (err) {
        box.innerHTML = '<div class="home-load err">球员数据读取失败：' + esc(err) +
          ' <button class="rf-btn" type="button" data-act="pl-reload">重试</button>' +
          ' <button class="rf-btn" type="button" data-act="pl-refresh">立即抓取</button></div>';
      } else {
        box.innerHTML = '<div class="home-load">还没有球员数据。' +
          '<button class="rf-btn" type="button" data-act="pl-refresh">立即抓取</button></div>';
      }
      return;
    }
    const lgs = data.leagues || {};
    const names = Object.keys(lgs);
    if (!names.length) { box.innerHTML = '<div class="home-load">暂无数据</div>'; return; }
    const lgName = lgs[state.playersLeague] ? state.playersLeague
      : (lgs['英超'] ? '英超' : names[0]);
    const lg = lgs[lgName];
    const cols = PL_STATS.map((x) => {
      const k = x[0];
      const rows = ((lg.stats || {})[k] || []).slice(0, 3).map((r, i) =>
        '<div class="pl-mini-row"><span class="pl-mini-rank">' + (r.rank || i + 1) + '</span>' +
        '<span class="pl-mini-name" title="' + esc(r.name) + '">' + esc(r.name) + '</span>' +
        '<span class="pl-mini-team">' + esc(r.team) + '</span>' +
        '<span class="pl-mini-v">' + esc(plValue(k, r.value)) + '</span></div>').join('');
      return '<div class="pl-mini-col"><div class="pl-mini-head">' + x[1] + '</div>' +
        (rows || '<div class="home-load small">暂无</div>') + '</div>';
    }).join('');
    box.innerHTML = '<div class="pl-mini">' + cols + '</div>' +
      '<div class="rank-tools" style="margin-bottom:0">' +
        '<span class="pill">' + esc(lgName) + ' · ' + esc(lg.season || '') + '</span>' +
        '<span class="pill">更新于 ' + esc(String(data.updatedAt || '').slice(0, 16)) + '</span>' +
        '<button class="rf-btn" type="button" data-act="go-players">查看完整 →</button></div>';
  }

  function fxFormHtml() {
    const iso = (d) => d.getFullYear() + '-' + ('0' + (d.getMonth() + 1)).slice(-2) +
      '-' + ('0' + d.getDate()).slice(-2);
    const t = iso(new Date());
    return '<div class="fx-form">' +
      '<div class="fx-form-grid">' +
        '<label class="fx-field"><span>日期</span>' +
          '<input class="text-input" type="date" id="fxDate" value="' + t + '"></label>' +
        '<label class="fx-field"><span>时间（可留空）</span><input class="text-input" id="fxTime" placeholder="20:00" maxlength="5"></label>' +
        '<label class="fx-field"><span>联赛</span><input class="text-input" id="fxLeague" placeholder="可留空" maxlength="12"></label>' +
        '<label class="fx-field"><span>主队</span><input class="text-input" id="fxHomeIn" list="teamOptions" placeholder="主队" maxlength="24"></label>' +
        '<label class="fx-field"><span>客队</span><input class="text-input" id="fxAwayIn" list="teamOptions" placeholder="客队" maxlength="24"></label>' +
      '</div>' +
      '<button class="hh-go fx-save" type="button" data-act="fx-save">保存这场对阵</button>' +
      '<p class="foot-note">独立于比分数据库，只写 数据/对阵表.json；保存后立即出现在上方对阵表</p>' +
    '</div>';
  }

  function renderHome() {
    const box = $('#view-home');
    if (!box) return;
    box.innerHTML = '<div class="grid">' +
      homeHeroCard() +
      quickPicksCard() +
      card('未来两日对阵', '自己录入 · 赛后行内录比分（同步进数据库）· 日期过了也不会删除', '<div id="homeFxBox"></div>', 'span-12') +
      card('录入对阵', '独立于比分数据库', fxFormHtml(), 'span-5') +
      card('联赛积分榜', '按数据库真实比分统计', '<div id="homeStBox"></div>', 'span-7') +
      card('球员数据排行', '每天 00:05 自动爬取 · 进球 / 助攻 / 评分', '<div id="homePlBox"></div>', 'span-12') +
    '</div>';
    $('#hhHome').value = state.params.home || '';
    $('#hhAway').value = state.params.away || '';
    state.homeHeroBound = { h: state.params.home || '', a: state.params.away || '' };
    paintHomeFx();
    paintHomeQuick();
    paintHomeSt();
    paintHomePl();
  }

  // 分析完成后原地刷新首页的「搜索对阵」与「结论速览」，不打断用户输入、不重绘其它卡片
  function refreshHomeSummary() {
    if (state.tab !== 'home' || !$('#view-home')) return;
    const active = document.activeElement;
    const hero = $('#homeHero');
    const hhH = $('#hhHome');
    const hhA = $('#hhAway');
    const bound = state.homeHeroBound || { h: '', a: '' };
    const edited = (hhH && hhH.value !== (bound.h || '')) ||
      (hhA && hhA.value !== (bound.a || ''));
    if (hero && !edited && !(active && hero.contains(active))) {
      hero.outerHTML = homeHeroCard();
      state.homeHeroBound = { h: state.params.home || '', a: state.params.away || '' };
    }
    const qp = $('#homeQuickPicks');
    const qpHtml = quickPicksCard();
    if (qp && !qpHtml) qp.remove();
    else if (qp && qpHtml && !(active && qp.contains(active))) qp.outerHTML = qpHtml;
    else if (!qp && qpHtml) {
      const grid = $('#view-home .grid');
      const anchor = $('#homeHero') || (grid && grid.firstElementChild);
      if (anchor) anchor.insertAdjacentHTML('afterend', qpHtml);
    }
    paintHomeQuick();
  }

  function homeAnalyze(h, a, league) {
    if (h == null) h = ($('#hhHome').value || '').trim();
    if (a == null) a = ($('#hhAway').value || '').trim();
    if (!h || !a) { toast('主队和客队都要选', true); return; }
    if (h === a) { toast('主客队不能是同一支球队', true); return; }
    if ((state.teams || []).indexOf(h) < 0) {
      toast('数据库里没有「' + h + '」，先到左侧「添加球队」录入', true);
      return;
    }
    if ((state.teams || []).indexOf(a) < 0) {
      toast('数据库里没有「' + a + '」，先到左侧「添加球队」录入', true);
      return;
    }
    state.params.home = h;
    state.params.away = a;
    state.params.matchLeague = league || '';   // 对阵表带入赛事名（杯赛识别用）
    const hi = $('#homeInput');
    const ai = $('#awayInput');
    if (hi) hi.value = h;
    if (ai) ai.value = a;
    renderAdj();
    switchTab('analysis');
    runAnalysis();
  }

  async function loadHomeFx() {
    if (state.homeFxPhase === 'loading') return;
    state.homeFxPhase = 'loading';
    if (!state.homeFx) paintHomeFx();
    try {
      state.homeFx = await api('/api/fixtures');
      state.homeFxError = '';
    } catch (e) {
      state.homeFxError = e.message;
    }
    state.homeFxPhase = '';
    paintHomeFx();
    paintHomeQuick();
  }

  async function loadHomeSt() {
    if (state.homeSt) { paintHomeSt(); return; }
    if (state.homeStPhase === 'loading') return;
    state.homeStPhase = 'loading';
    state.homeStError = '';
    paintHomeSt();
    try {
      state.homeSt = await api('/api/standings', payload(), { timeout: 25000 });
      state.homeStError = '';
    } catch (e) {
      state.homeStError = (e && e.message) || '积分榜读取失败';
    }
    state.homeStPhase = '';
    paintHomeSt();
  }

  async function loadPlayers() {
    if (state.playersPhase === 'loading') return;
    state.playersPhase = 'loading';
    paintHomePl();
    paintPlayers();
    try {
      const r = await api('/api/players', undefined, { timeout: 15000 });
      state.players = r;
      state.playersError = '';
      const st = r.status || {};
      if (!r.data && !st.lastError) {
        if (!st.busy) {
          try {
            const rr = await api('/api/players/refresh', {}, { timeout: 20000 });
            if (r.status && rr.status) r.status = rr.status;
          } catch (e) {
            state.playersError = '触发抓取失败：' + ((e && e.message) || '网络错误');
          }
        }
        if (!state.playersError) pollPlayers(5000);
      } else if (st.busy) {
        pollPlayers(5000);
      }
    } catch (e) {
      state.playersError = (e && e.message) || '网络错误';
    }
    state.playersPhase = '';
    paintHomePl();
    paintPlayers();
  }

  function stopPlayersPoll() {
    if (state.plPoll) { clearTimeout(state.plPoll); state.plPoll = null; }
    state.plPollStart = 0;
  }

  function pollPlayers(delay) {
    stopPlayersPoll();
    state.plPollStart = Date.now();
    const schedule = (ms) => {
      state.plPoll = setTimeout(async () => {
        state.plPoll = null;
        let r = null;
        try {
          r = await api('/api/players', undefined, { timeout: 15000 });
        } catch (e) {
          state.playersError = '读取球员数据失败：' + ((e && e.message) || '网络错误');
          stopPlayersPoll();
          paintHomePl();
          paintPlayers();
          return;
        }
        state.playersError = '';
        state.players = r;
        paintHomePl();
        paintPlayers();
        const st = (r && r.status) || {};
        if (st.busy) {
          if (Date.now() - state.plPollStart > 10 * 60 * 1000) {
            state.playersError = '球员数据抓取超过 10 分钟仍未完成，已停止自动刷新，可稍后重试';
            stopPlayersPoll();
            paintHomePl();
            paintPlayers();
            return;
          }
          schedule(5000);
          return;
        }
        if (!r.data && st.lastError) state.playersError = st.lastError;
        stopPlayersPoll();
      }, delay || 5000);
    };
    schedule(delay || 5000);
  }

  async function refreshPlayers() {
    try {
      const r = await api('/api/players/refresh', {}, { timeout: 20000 });
      toast(r.started ? '已开始抓取球员数据（约 1 分钟）' : '抓取任务已在跑，稍等');
      state.playersError = '';
      if (state.players) state.players.status = r.status || {};
      else state.players = { data: null, status: r.status || {} };
      paintHomePl();
      paintPlayers();
      pollPlayers(4000);
    } catch (e) {
      toast('触发失败：' + ((e && e.message) || '网络错误'), true);
    }
  }

  function reloadPlayers() {
    state.playersError = '';
    stopPlayersPoll();
    loadPlayers();
  }

  async function saveFxManual() {
    const body = {
      date: $('#fxDate').value,
      time: ($('#fxTime').value || '').trim(),
      league: ($('#fxLeague').value || '').trim(),
      home: ($('#fxHomeIn').value || '').trim(),
      away: ($('#fxAwayIn').value || '').trim(),
    };
    try {
      await api('/api/fixtures/add', body);
      toast('已保存：' + body.home + ' vs ' + body.away);
      $('#fxHomeIn').value = '';
      $('#fxAwayIn').value = '';
      state.homeFx = null;
      await loadHomeFx();
    } catch (e) {
      toast('保存失败：' + e.message, true);
    }
  }

  async function deleteFxManual(id) {
    try {
      await api('/api/fixtures/delete', { id: id });
      toast('已删除这场对阵');
      if (state.fxEdit === id) state.fxEdit = '';
      state.homeFx = null;
      await loadHomeFx();
    } catch (e) {
      toast('删除失败：' + e.message, true);
    }
  }

  function fxScoreEdit(id) {
    state.fxEdit = state.fxEdit === id ? '' : id;
    paintHomeFx();
  }

  async function saveFixtureScore(id) {
    const h = $('#fxScH');
    const a = $('#fxScA');
    const hg = h ? h.value.trim() : '';
    const ag = a ? a.value.trim() : '';
    if (hg === '' || ag === '') { toast('主队和客队的进球都要填', true); return; }
    const saveBtn = $('.fx-sc-save');
    if (saveBtn) { saveBtn.disabled = true; saveBtn.textContent = '保存中…'; }
    try {
      const r = await api('/api/fixtures/score', { id: id, hg: Number(hg), ag: Number(ag) });
      state.fxEdit = '';
      toast('比分 ' + hg + ' : ' + ag + ' 已记下 · ' +
        (r.db === 'updated' ? '数据库里这场已改成新比分'
          : r.db === 'added' ? '已同步进数据库，模型会自动重算'
            : '数据库里已有同样的比分'));
      state.homeFx = null;
      await loadHomeFx();
      if (r.db === 'added' || r.db === 'updated') {
        state.homeSt = null;            // 数据库变了，首页积分榜预览也刷新
        refreshDatasets();
        loadHomeSt();
      }
    } catch (e) {
      if (saveBtn) { saveBtn.disabled = false; saveBtn.textContent = '保存'; }
      toast('保存失败：' + e.message, true);
    }
  }

  function loadHome() {
    loadHomeFx();
    loadHomeSt();
    loadPlayers();
  }

  // ---------------------------------------------------------------- 球员榜
  function renderPlayers() {
    const box = $('#view-players');
    if (!box) return;
    box.innerHTML = '<div class="grid"><section class="card span-12">' +
      '<div class="card-head"><div class="card-title"><i></i>球员数据排行</div>' +
        '<span class="card-note">FotMob 联赛榜单 · 每天 00:05 自动爬取 · 每榜前 15 名</span></div>' +
      '<div id="plBody"></div>' +
    '</section></div>';
    paintPlayers();
  }

  function paintPlayers() {
    const box = $('#plBody');
    if (!box) return;
    const p = state.players || {};
    const data = p.data;
    const st = p.status || {};
    if (!data) {
      const err = state.playersError || st.lastError;
      if (state.playersPhase === 'loading') {
        box.innerHTML = '<div class="home-load"><span class="spinner"></span>正在读取球员数据…</div>';
        return;
      }
      box.innerHTML = st.busy
        ? '<div class="home-load"><span class="spinner"></span>首次抓取中…（8 个联赛 × 3 个榜单，约 1 分钟）</div>'
        : (err ? '<div class="home-load err">上次抓取失败：' + esc(err) + '</div>' : '') +
          '<div style="margin:12px 0">' +
            (err ? '<button class="rf-btn" type="button" data-act="pl-reload">重试读取</button> ' : '') +
            '<button class="rf-btn" type="button" data-act="pl-refresh">立即抓取</button></div>';
      return;
    }
    const lgs = data.leagues || {};
    const names = Object.keys(lgs);
    if (!names.length) { box.innerHTML = '<div class="home-load">暂无数据</div>'; return; }
    if (!lgs[state.playersLeague]) {
      state.playersLeague = lgs['英超'] ? '英超' : names[0];
    }
    const lg = lgs[state.playersLeague];
    const lgBtns = names.map((n) => '<button class="st-sort' +
      (n === state.playersLeague ? ' is-on' : '') + '" type="button" data-act="pl-league"' +
      ' data-lg="' + esc(n) + '">' + esc(n) + '</button>').join('');
    const statBtns = PL_STATS.map((x) => '<button class="st-sort' +
      (x[0] === state.playersStat ? ' is-on' : '') + '" type="button" data-act="pl-stat"' +
      ' data-stat="' + x[0] + '">' + x[1] + '</button>').join('');
    const rows = (lg.stats || {})[state.playersStat] || [];
    const valHead = state.playersStat === 'rating' ? '评分'
      : state.playersStat === 'goals' ? '进球' : '助攻';
    const body = rows.length
      ? '<div class="table-wrap"><table class="data pl-table"><thead><tr>' +
        '<th>#</th><th>球员</th><th>球队</th><th>' + valHead + '</th><th>出场</th><th>分钟</th>' +
        '</tr></thead><tbody>' +
        rows.map((r) => '<tr>' +
          '<td class="mono">' + (r.rank == null ? '—' : r.rank) + '</td>' +
          '<td class="strong">' + esc(r.name) + '</td>' +
          '<td>' + esc(r.team) + '</td>' +
          '<td class="mono">' + esc(plValue(state.playersStat, r.value)) + '</td>' +
          '<td class="mono dim">' + (r.matches == null ? '—' : r.matches) + '</td>' +
          '<td class="mono dim">' + (r.minutes == null ? '—' : r.minutes) + '</td></tr>').join('') +
        '</tbody></table></div>'
      : '<div class="home-load small">这个榜单暂无数据</div>';
    box.innerHTML =
      '<div class="rank-tools"><span class="st-sorts">' + lgBtns + '</span>' +
        '<span class="rank-status">更新时间 ' + esc(String(data.updatedAt || '').slice(0, 16)) +
        '（每日 00:05 自动更新）</span>' +
        '<button class="rf-btn" type="button" data-act="pl-refresh">立即更新</button></div>' +
      '<div class="rank-tools"><span class="st-sorts">' + statBtns + '</span>' +
        '<span class="pill">' + esc(lg.season || '') + ' 赛季</span>' +
        (st.busy ? '<span class="pill gold">● 正在抓取…</span>' : '') + '</div>' +
      body +
      (data.errors && data.errors.length
        ? '<p class="card-note" style="margin:10px 0 0">部分联赛没抓到：' +
          esc(data.errors.join('；')) + '</p>' : '');
  }

  // ---------------------------------------------------------------- 球队对比
  function cmpRowHtml(label, va, vb, opt) {
    opt = opt || {};
    const dg = opt.digits == null ? 2 : opt.digits;
    const lowerBetter = !!opt.lowerBetter;
    const max = Math.max(Math.abs(va || 0), Math.abs(vb || 0), 1e-9);
    const wa = Math.max(2, Math.abs(va || 0) / max * 100);
    const wb = Math.max(2, Math.abs(vb || 0) / max * 100);
    const aWin = va != null && vb != null && (lowerBetter ? va < vb : va > vb);
    const bWin = va != null && vb != null && (lowerBetter ? vb < va : vb > va);
    const fmt = (v) => (v == null ? '—' : Number(v).toFixed(dg));
    return '<div class="cmp-row">' +
      '<span class="cmp-v a' + (aWin ? ' win' : '') + '">' + fmt(va) + '</span>' +
      '<div class="cmp-track a"><i class="' + (aWin ? 'win' : '') + '" style="width:' + wa.toFixed(1) + '%"></i></div>' +
      '<span class="cmp-k">' + label + '</span>' +
      '<div class="cmp-track b"><i class="' + (bWin ? 'win' : '') + '" style="width:' + wb.toFixed(1) + '%"></i></div>' +
      '<span class="cmp-v b' + (bWin ? ' win' : '') + '">' + fmt(vb) + '</span>' +
    '</div>';
  }

  function cmpFormSide(p) {
    const r = p.recentForm;
    if (!r || !r.n) {
      return '<div class="rf-side"><div class="rf-head"><span class="rf-team">' +
        esc(p.team) + '</span></div><div class="rf-sum dim">暂时没有比赛</div></div>';
    }
    const chips = r.games.map((g) =>
      '<span class="rf-chip ' + g.res + '" title="' + esc(g.date) + ' · ' + g.venue + '场对阵 ' +
        esc(g.opp) + ' · ' + esc(g.score) + '">' + { W: '胜', D: '平', L: '负' }[g.res] + '</span>').join('');
    const fr = r.points / (r.n * 3);
    const tone = fr >= 0.65 ? 'hot' : (fr <= 0.30 ? 'cold' : '');
    const toneTxt = fr >= 0.65 ? '状态火热' : (fr <= 0.30 ? '状态低迷' : '状态中性');
    return '<div class="rf-side">' +
      '<div class="rf-head"><span class="rf-team">' + esc(p.team) + '</span>' +
        '<span class="rf-sum">近 ' + r.n + ' 场 <b>' + r.w + '胜' + r.d + '平' + r.l + '负</b>' +
          ' · 场均进 <b>' + num(r.gfAvg) + '</b> 失 <b>' + num(r.gaAvg) + '</b>' +
          ' · <span class="rf-tone ' + tone + '">' + toneTxt + '</span></span></div>' +
      '<div class="rf-games">' + chips + '</div>' +
    '</div>';
  }

  function renderCompareResult(d) {
    const box = $('#cmpBody');
    if (!box) return;
    const A = d.a, B = d.b, m = d.matchup, h = d.h2h;
    const side = (p, cls) =>
      '<div class="cmp-hero-side ' + cls + '">' +
        tbadge(p.team, 'crest-lg') +
        '<span class="cmp-hero-name" data-open-team="' + esc(p.team) +
          '" title="点击查看 ' + esc(p.team) + ' 的球队卡">' + esc(p.team) + '</span>' +
        '<span class="cmp-hero-sub">' +
          (p.league ? '<span class="tag-league">' + esc(p.league) + '</span>' : '') +
          '<span>实力榜 #' + p.rankOverall + '/' + p.nTeams + '</span>' +
          '<span>' + p.games + ' 场样本</span></span>' +
      '</div>';
    const seg = (cls, p, label) =>
      '<div class="prob-seg ' + cls + '" style="width:' + (p * 100).toFixed(2) + '%">' +
        '<span class="v">' + pct(p) + '</span>' +
        (p > 0.085 ? '<span class="k">' + label + '</span>' : '') +
      '</div>';

    const idx = cmpRowHtml('进攻指数', A.attack, B.attack) +
      cmpRowHtml('防守指数', A.defense, B.defense, { lowerBetter: true }) +
      cmpRowHtml('综合指数', A.overall, B.overall) +
      cmpRowHtml('跨联综合', A.crossOverall, B.crossOverall) +
      cmpRowHtml('参考综合', A.refOverall, B.refOverall) +
      '<p class="card-note" style="margin:10px 0 0">进攻 &gt; 1 表示比联赛平均强；防守 &lt; 1 表示更难丢球；' +
      '综合 = 进攻 ÷ 防守；跨联综合 = 综合 × 联赛强度（' + esc(A.league || '未分配') + ' ×' + num(A.strength) +
      ' vs ' + esc(B.league || '未分配') + ' ×' + num(B.strength) + '）；' +
      '参考综合 = 综合 × 赛程含金量 × 样本可信度（实力榜默认口径）。同联赛对比看「综合指数」即可。</p>';

    const statRow = (label, va, vb) =>
      '<tr><td class="strong">' + label + '</td>' +
      '<td class="mono">' + va + '</td><td class="mono">' + vb + '</td></tr>';
    const wdl = (x) => x.w + '-' + x.d + '-' + x.l;
    const stats = '<div class="table-wrap"><table class="data">' +
      '<thead><tr><th>指标</th><th>' + esc(A.team) + '</th><th>' + esc(B.team) + '</th></tr></thead><tbody>' +
      statRow('场次', A.total.games, B.total.games) +
      statRow('胜-平-负', wdl(A.total), wdl(B.total)) +
      statRow('场均进球', num(A.total.gfAvg), num(B.total.gfAvg)) +
      statRow('场均失球', num(A.total.gaAvg), num(B.total.gaAvg)) +
      statRow('场均积分', num(A.total.ppg), num(B.total.ppg)) +
      statRow('主场战绩', wdl(A.home), wdl(B.home)) +
      statRow('客场战绩', wdl(A.away), wdl(B.away)) +
      statRow('预期进/失（主场）',
        num(A.vsAvg.homeFor) + ' / ' + num(A.vsAvg.homeAgainst),
        num(B.vsAvg.homeFor) + ' / ' + num(B.vsAvg.homeAgainst)) +
      '</tbody></table></div>' +
      '<p class="card-note" style="margin:10px 0 0">预期进/失 = 对联赛平均对手的期望，不含赛前修正。</p>';

    // 历史交锋：直接复用 h2hBlock（构造它认识的字段）
    const h2hHtml = h2hBlock({
      fixture: { home: A.team, away: B.team },
      h2h: { games: h.games, homeWins: h.aWins, draws: h.draws, awayWins: h.bWins,
             avgHome: h.avgA, avgAway: h.avgB, recent: h.recent },
    });

    box.innerHTML = '<div class="grid">' +
      '<section class="card hero span-12">' +
        '<div class="cmp-hero-top">' +
          side(A, 'a') +
          '<div class="cmp-mid">' +
            '<div class="cmp-caption">中立场对决（不含赛前修正）</div>' +
            '<div class="prob-wrap"><div class="prob-bar">' +
              seg('home', m.pA, esc(A.team) + ' 胜') +
              seg('draw', m.pD, '平') +
              seg('away', m.pB, esc(B.team) + ' 胜') +
            '</div></div>' +
            '<div class="cmp-meta">λ ' + num(m.lambdaA) + ' : ' + num(m.lambdaB) +
              ' · 最可能比分 ' + m.topScore + '（' + pct(m.topScoreP) + '）' +
              (m.leagueRatio !== 1 ? ' · 联赛强度修正 ×' + num(m.leagueRatio, 3) : '') + '</div>' +
          '</div>' +
          side(B, 'b') +
        '</div>' +
        '<div class="cmp-actions">' +
          '<button class="rf-btn" type="button" data-act="cmp-analyze">用这两队做完整分析 →</button>' +
          '<span class="cmp-hint">' + esc(d.dataName) + ' · ' + d.nMatches +
            ' 场样本 · 参考日 ' + esc(d.refDate) + '</span>' +
        '</div>' +
      '</section>' +
      card('实力指数对比', '联赛平均 = 1.00', idx, 'span-7') +
      card('战绩对比', '全部历史 · 积分按 3/1/0', stats, 'span-5') +
      card('近期状态', '最近 5 场 · 最近在前',
        '<div class="rf-wrap">' + cmpFormSide(A) + cmpFormSide(B) + '</div>', 'span-12') +
      card('历史交锋', esc(A.team) + ' 视角', h2hHtml, 'span-12') +
    '</div>';
  }

  function renderCompareShell() {
    const host = $('#view-compare');
    if (!host) return;
    const p = state.params;
    const a = state.cmp.a || p.home || (state.teams[0] || '');
    const b = state.cmp.b || p.away || (state.teams[1] || '');
    state.cmp.a = a;
    state.cmp.b = b;
    host.innerHTML =
      '<section class="card span-12">' +
        '<div class="cmp-pick">' +
          '<div class="cmp-pick-side"><label>球队 A</label>' +
            '<input id="cmpA" class="text-input team-input" list="teamOptions" autocomplete="off" ' +
              'spellcheck="false" placeholder="输入或选择球队" value="' + esc(a) + '"></div>' +
          '<span class="cmp-vs">VS</span>' +
          '<div class="cmp-pick-side"><label>球队 B</label>' +
            '<input id="cmpB" class="text-input team-input" list="teamOptions" autocomplete="off" ' +
              'spellcheck="false" placeholder="输入或选择球队" value="' + esc(b) + '"></div>' +
          '<button class="cmp-run" id="cmpRun" type="button">开始对比</button>' +
        '</div>' +
        '<p class="card-note" style="margin:10px 0 0">按当前数据源与模型参数计算（半衰期 ' +
          p.halfLife + ' 天 · 岭正则 ' + Number(p.ridge).toFixed(2) +
          '）· 中立场对决不含赛前修正 · 支持输入队名片段检索</p>' +
      '</section>' +
      '<div id="cmpBody"></div>';
    if (a && b && a !== b) runCompare();
    else $('#cmpBody').innerHTML = '<div class="cmp-loading">选两支球队开始对比</div>';
  }

  function renderCompare() {
    const aEl = $('#cmpA'), bEl = $('#cmpB');
    if (!aEl) { renderCompareShell(); return; }
    // 壳已存在：首次进入时分析可能还没跑完，补全空输入
    if (!aEl.value && state.params.home) { aEl.value = state.params.home; state.cmp.a = state.params.home; }
    if (bEl && !bEl.value && state.params.away) { bEl.value = state.params.away; state.cmp.b = state.params.away; }
    if (state.cmp.result) renderCompareResult(state.cmp.result);
    else if (aEl.value && bEl && bEl.value && aEl.value !== bEl.value) runCompare();
  }

  async function runCompare() {
    const aEl = $('#cmpA'), bEl = $('#cmpB');
    const a = (aEl ? aEl.value : state.cmp.a || '').trim();
    const b = (bEl ? bEl.value : state.cmp.b || '').trim();
    if (!a || !b) { toast('两支球队都要选', true); return; }
    if (a === b) { toast('选两支不同的球队才能对比', true); return; }
    if (state.cmp.busy) return;
    state.cmp.busy = true;
    state.cmp.a = a;
    state.cmp.b = b;
    const box = $('#cmpBody');
    const btn = $('#cmpRun');
    if (box) box.innerHTML = '<div class="cmp-loading">对比中…</div>';
    if (btn) { btn.disabled = true; btn.textContent = '对比中…'; }
    try {
      const body = {
        dataFile: state.params.dataFile, teamA: a, teamB: b,
        halfLife: state.params.halfLife, ridge: state.params.ridge,
      };
      if (state.params.dataFile === MANUAL_KEY) body.matches = state.matches;
      const d = await api('/api/compare', body);
      state.cmp.result = d;
      renderCompareResult(d);
    } catch (e) {
      if (box) box.innerHTML = '<div class="error-box">' + esc(e.message) + '</div>';
    } finally {
      state.cmp.busy = false;
      const btn2 = $('#cmpRun');
      if (btn2) { btn2.disabled = false; btn2.textContent = '开始对比'; }
    }
  }

  function cmpAnalyze() {
    const d = state.cmp.result;
    if (!d) return;
    state.params.home = d.a.team;
    state.params.away = d.b.team;
    state.params.matchLeague = '';
    const hi = $('#homeInput');
    const ai = $('#awayInput');
    if (hi) hi.value = d.a.team;
    if (ai) ai.value = d.b.team;
    switchTab('analysis');
    runAnalysis();
  }

  // ---------------------------------------------------------------- 球队详情
  let teamSeq = 0;
  let teamDetail = null;

  function tdFrHtml(r, i) {
    return '<div class="td-fr" data-i="' + i + '">' +
      '<span class="fr ' + r.res + '">' + ({ W: '胜', D: '平', L: '负' }[r.res]) + '</span>' +
      '<span class="td-fr-date">' + esc(String(r.date).slice(5)) + '</span>' +
      '<span class="td-fr-opp">' + (r.venue === 'H' ? '主' : '客') + ' ' +
        '<span class="team-link" data-open-team="' + esc(r.opp) + '" title="点击查看 ' + esc(r.opp) + ' 的球队卡">' + esc(r.opp) + '</span></span>' +
      '<span class="td-fr-score">' + r.gf + '-' + r.ga + '</span>' +
      (r.ht ? '<span class="td-fr-ht" title="半场比分">半 ' + esc(r.ht) + '</span>' : '') +
      '<button class="td-fr-edit" data-edit="' + i + '" title="修改这一场">✎</button>' +
    '</div>';
  }

  function tdFrForm(r, i) {
    const home = r.venue === 'H';
    const htp = String(r.ht || '').split('-');
    const hth = htp.length === 2 ? htp[0] : '';
    const hta = htp.length === 2 ? htp[1] : '';
    return '<div class="td-fr is-editing" data-i="' + i + '">' +
      '<input class="td-me-date" type="date" value="' + esc(r.date) + '" title="日期">' +
      '<select class="td-me-venue" title="本队主/客">' +
        '<option value="H"' + (home ? ' selected' : '') + '>主</option>' +
        '<option value="A"' + (home ? '' : ' selected') + '>客</option></select>' +
      '<input class="td-me-opp" list="teamOptions" value="' + esc(r.opp) + '" maxlength="24" placeholder="对手">' +
      '<span class="td-me-score" title="本队进球 - 对方进球">' +
        '<input class="td-me-gf" type="number" min="0" max="30" value="' + r.gf + '">' +
        '<span>-</span>' +
        '<input class="td-me-ga" type="number" min="0" max="30" value="' + r.ga + '">' +
      '</span>' +
      '<span class="td-me-ht" title="半场比分（可选）：本队 - 对方">半 ' +
        '<input class="td-me-hth" type="number" min="0" max="30" value="' + hth + '" placeholder="—">' +
        '<span>-</span>' +
        '<input class="td-me-hta" type="number" min="0" max="30" value="' + hta + '" placeholder="—">' +
      '</span>' +
      '<span class="td-me-actions">' +
        '<button class="td-me-save" data-i="' + i + '">保存</button>' +
        '<button class="td-me-cancel" data-i="' + i + '">取消</button>' +
      '</span>' +
    '</div>';
  }

  const tdIdx = (label, value, rankText) =>
    '<div class="td-idx-cell">' +
      '<div class="k">' + label + '</div>' +
      '<div class="v">' + num(value) + '</div>' +
      '<div class="s">' + rankText + '</div>' +
    '</div>';

  const tdStatRow = (label, b) =>
    '<tr>' +
      '<td class="strong">' + label + '</td>' +
      '<td>' + b.games + '</td>' +
      '<td>' + b.w + '-' + b.d + '-' + b.l + '</td>' +
      '<td>' + b.gf + ' / ' + b.ga + '</td>' +
      '<td>' + num(b.gfAvg) + '</td>' +
      '<td>' + num(b.gaAvg) + '</td>' +
      '<td>' + b.pts + '</td>' +
    '</tr>';

  const tdVsRow = (label, f, a) =>
    '<div class="td-vs-row"><span>' + label + '</span>' +
      '<span>预期进 <b class="g">' + num(f) + '</b> · 失 <b class="r">' + num(a) + '</b></span></div>';

  function teamDetailHtml(t) {
    const form = (t.recent || []).map((r, i) => tdFrHtml(r, i)).join('');
    const similar = (t.similar || [])
      .filter((s) => !state.hintHidden[hintKey(t.team, s.team)])
      .map((s) =>
        '<div class="td-sim">' +
          '<span class="td-sim-name">' + esc(s.team) + '</span>' +
          '<span class="td-sim-meta">' + s.games + ' 场 · ' + esc(s.reason) + '</span>' +
          '<button class="td-merge" data-keep="' + esc(t.team) + '" data-drop="' + esc(s.team) + '" ' +
            'title="把「' + esc(s.team) + '」并入本队">合并到本队</button>' +
          '<button class="td-merge-ignore" data-a="' + esc(t.team) + '" data-b="' + esc(s.team) + '">忽略</button>' +
        '</div>').join('');
    const similarBox = similar
      ? '<section class="td-box td-full td-warn">' +
          '<div class="td-h">疑似同一支球队</div>' + similar +
          '<div class="td-note">只是提醒，不会自动合并。确认是同一支球队后再合并；数据源文件会先自动备份。</div>' +
        '</section>'
      : '';

    const split = t.split
      ? '<div class="td-split">' +
          '<span>主场：进攻 ×<b>' + num(t.split.homeAtt) + '</b> · 失球 ×<b>' + num(t.split.homeDef) + '</b></span>' +
          '<span>客场：进攻 ×<b>' + num(t.split.awayAtt) + '</b> · 失球 ×<b>' + num(t.split.awayDef) + '</b></span>' +
        '</div>'
      : '<div class="td-note">每队样本不足，模型未启用主客拆分（每队加权 ≥12 场才启用）。</div>';

    const lgOpts = (t.leagueOptions || []).slice();
    if (t.league && lgOpts.indexOf(t.league) < 0) lgOpts.push(t.league);
    const lgbar = '<div class="td-lgbar">' +
      '<span class="td-lgbar-k">联赛归属</span>' +
      '<select class="td-league-sel" title="分配联赛后，跨联赛对阵会按联赛强度折算；同联赛对阵强度自动抵消">' +
        '<option value=""' + (t.league ? '' : ' selected') + '>（未分配）</option>' +
        lgOpts.map((n) => '<option value="' + esc(n) + '"' +
          (n === t.league ? ' selected' : '') + '>' + esc(n) + '</option>').join('') +
      '</select>' +
      (t.league
        ? '<span class="td-lgbar-tip">跨联赛对阵按联赛强度折算 · 同联赛自动抵消</span>'
        : (t.leagueGuess
            ? '<span class="td-lgbar-tip">未保存归属，分析时按词典自动识别为「' + esc(t.leagueGuess) + '」</span>'
            : '<span class="td-lgbar-tip">未分配时跨联赛对阵按强度 1.00 处理</span>')) +
    '</div>';

    return '<div class="td-hero">' +
        tbadge(t.team, 'crest-lg') +
        '<div class="td-hero-txt">' +
          '<div class="td-name">' + esc(t.team) +
            '<button class="td-rename" type="button" title="修改球队名字：数据文件里所有比赛的主客两侧会同步改名">✎ 改名</button></div>' +
          '<div class="td-sub">' +
            (t.league
              ? '<span class="tag-league">' + esc(t.league) + '</span> · '
              : (t.leagueGuess
                  ? '<span class="tag-league is-guess" title="未保存归属，分析时按内置词典自动识别">自动 ' + esc(t.leagueGuess) + '</span> · '
                  : '')) +
            esc(t.dataName) + ' · ' + t.games + ' 场样本 · 半衰期 ' +
            t.halfLife + ' 天 · 参考日 ' + esc(t.refDate) + ' · 点 ✎ 可改比赛、队名</div>' +
        '</div>' +
        '<div class="td-ranks">' +
          '<span class="pill green">实力榜 <b>#' + t.rankOverall + '</b>/' + t.nTeams + '</span>' +
          '<span class="pill">进攻 <b>#' + t.rankAttack + '</b></span>' +
          '<span class="pill">防守 <b>#' + t.rankDefense + '</b></span>' +
        '</div>' +
        '<div class="td-fix">' +
          '<button class="td-fix-btn" data-fix="home" type="button" ' +
            'title="把 ' + esc(t.team) + ' 设为主队并立刻分析">设为主队</button>' +
          '<button class="td-fix-btn" data-fix="away" type="button" ' +
            'title="把 ' + esc(t.team) + ' 设为客队并立刻分析">设为客队</button>' +
        '</div>' +
      '</div>' +
      lgbar +
      '<div class="td-kpis">' +
        '<div class="td-kpi"><div class="k">战绩</div><div class="v">' +
          t.total.w + '胜 ' + t.total.d + '平 ' + t.total.l + '负</div>' +
          '<div class="s">' + t.total.games + ' 场 · ' + t.total.pts + ' 分</div></div>' +
        '<div class="td-kpi green"><div class="k">场均进球</div><div class="v">' + num(t.total.gfAvg) +
          '</div><div class="s">共进 ' + t.total.gf + ' 球</div></div>' +
        '<div class="td-kpi"><div class="k">场均失球</div><div class="v">' + num(t.total.gaAvg) +
          '</div><div class="s">共丢 ' + t.total.ga + ' 球</div></div>' +
        '<div class="td-kpi"><div class="k">净胜球</div><div class="v">' +
          (t.total.gf - t.total.ga > 0 ? '+' : '') + (t.total.gf - t.total.ga) +
          '</div><div class="s">进 ' + t.total.gf + ' · 失 ' + t.total.ga + '</div></div>' +
      '</div>' +
      '<div class="td-cols">' +
        '<section class="td-box">' +
          '<div class="td-h">模型指数 <span>联赛平均 = 1.00</span></div>' +
          '<div class="td-idx">' +
            tdIdx('进攻', t.attack, '第 ' + t.rankAttack + ' / ' + t.nTeams) +
            tdIdx('防守', t.defense, '第 ' + t.rankDefense + ' / ' + t.nTeams) +
            tdIdx('综合', t.overall, '进攻 ÷ 防守') +
            tdIdx('参考综合', t.refOverall, '实力榜第 ' + t.rankOverall + ' / ' + t.nTeams) +
          '</div>' +
          '<div class="td-note">进攻 &gt; 1 表示比联赛平均强；防守 &lt; 1 表示比平均更难丢球；综合 = 进攻 ÷ 防守；' +
            '参考综合 = 综合 × 赛程含金量 ' + num(t.sos, 2) + ' × 样本可信度 ' + num(t.trust, 2) +
            '（低含金量对局与小样本会被压低，实力榜默认口径）。</div>' +
          split +
        '</section>' +
        '<section class="td-box">' +
          '<div class="td-h">对联赛平均对手的预期</div>' +
          '<div class="td-vs">' +
            tdVsRow('主场', t.vsAvg.homeFor, t.vsAvg.homeAgainst) +
            tdVsRow('客场', t.vsAvg.awayFor, t.vsAvg.awayAgainst) +
          '</div>' +
          '<div class="td-note">按联赛场均 ' + num(t.leagueAvg) + ' 球、主场系数 ×' +
            num(t.homeAdvMult) + ' 折算，不含任何赛前修正。</div>' +
        '</section>' +
      '</div>' +
      '<section class="td-box td-full">' +
        '<div class="td-h">主客场战绩</div>' +
        '<table class="td-table">' +
          '<thead><tr><th>范围</th><th>场次</th><th>胜-平-负</th><th>进 / 失</th>' +
          '<th>场均进</th><th>场均失</th><th>积分</th></tr></thead>' +
          '<tbody>' +
            tdStatRow('总计', t.total) +
            tdStatRow('主场', t.home) +
            tdStatRow('客场', t.away) +
          '</tbody></table>' +
      '</section>' +
      similarBox +
      '<section class="td-box td-full">' +
        '<div class="td-h">最近 ' + (t.recent || []).length +
        ' 场 <span>点 ✎ 修改 · 点「补录」把新比赛直接写进当前数据源</span>' +
        '<button class="td-fr-add" type="button" data-add-match="1" ' +
          'title="以本队为中心补录一场比赛（只需填对手和比分）">＋ 补录比赛</button></div>' +
        '<div class="td-form">' + form + '</div>' +
      '</section>';
  }

  function openTeam(team) {
    const modal = $('#teamModal');
    const body = $('#teamModalBody');
    if (!modal || !body) return;
    modal.classList.add('show');
    modal.setAttribute('aria-hidden', 'false');
    document.body.classList.add('modal-open');
    body.innerHTML = '<div class="skeleton" style="height:200px"></div>';
    const seq = ++teamSeq;
    const p = state.params;
    const req = { dataFile: p.dataFile, team: team, halfLife: p.halfLife, ridge: p.ridge };
    if (p.dataFile === MANUAL_KEY) req.matches = state.matches;
    return api('/api/team', req).then((d) => {
      if (seq !== teamSeq) return;
      teamDetail = d;
      body.innerHTML = teamDetailHtml(d);
    }).catch((e) => {
      if (seq !== teamSeq) return;
      body.innerHTML = '<div class="error-box">' + esc(e.message) + '</div>';
    });
  }

  function closeTeam() {
    const modal = $('#teamModal');
    if (!modal) return;
    teamSeq += 1;
    teamDetail = null;
    // aria-hidden 前先把焦点从弹窗内移出，否则浏览器报 a11y 警告
    const focused = document.activeElement;
    if (focused && modal.contains(focused) && focused.blur) focused.blur();
    modal.classList.remove('show');
    modal.setAttribute('aria-hidden', 'true');
    document.body.classList.remove('modal-open');
  }

  // ---------------------------------------------------------------- 球队改名
  let teamRenameBackup = '';

  function startTeamRename() {
    const t = teamDetail;
    const box = $('#teamModalBody .td-name');
    if (!t || !box || box.classList.contains('is-editing')) return;
    teamRenameBackup = box.innerHTML;
    box.classList.add('is-editing');
    box.innerHTML =
      '<input class="td-rename-input" type="text" maxlength="24" value="' + esc(t.team) + '" ' +
        'placeholder="新队名" spellcheck="false">' +
      '<button class="td-rename-save" type="button">保存</button>' +
      '<button class="td-rename-cancel" type="button">取消</button>';
    const input = box.querySelector('.td-rename-input');
    if (input) { input.focus(); input.select(); }
  }

  function cancelTeamRename() {
    const box = $('#teamModalBody .td-name.is-editing');
    if (!box) return;
    box.classList.remove('is-editing');
    box.innerHTML = teamRenameBackup;
  }

  async function saveTeamRename() {
    const t = teamDetail;
    const box = $('#teamModalBody .td-name.is-editing');
    if (!t || !box) return;
    const input = box.querySelector('.td-rename-input');
    const name = ((input && input.value) || '').trim();
    const old = t.team;
    if (!name) { toast('队名不能为空', true); return; }
    if (name === old) { cancelTeamRename(); return; }
    if (name.length > 24) { toast('队名最多 24 个字', true); return; }
    if ((state.teams || []).some((x) => x === name)) {
      // 已存在同名球队：改名转为合并（把本队全部比赛并入同名队）
      cancelTeamRename();
      toast('已有同名球队「' + name + '」，改为合并…');
      mergeTeams(name, old);
      return;
    }
    const btn = box.querySelector('.td-rename-save');
    if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
    try {
      if (state.params.dataFile === MANUAL_KEY) {
        let hit = 0;
        state.matches.forEach((m) => {
          if (m.home === old) { m.home = name; hit += 1; }
          if (m.away === old) { m.away = name; hit += 1; }
        });
        if (!hit) throw new Error('录入列表里没有「' + old + '」的比赛');
        saveManual();
        renderManual();
        paintDatasetMeta(MANUAL_KEY);
        if (state.tab === 'data') renderManualData($('#view-data'));
      } else {
        await api('/api/team/rename', {
          dataFile: state.params.dataFile, old: old, new: name,
        });
        await refreshDatasets();
      }
      const p = state.params;
      if (p.home === old) { p.home = name; const h = $('#homeInput'); if (h) h.value = name; }
      if (p.away === old) { p.away = name; const a = $('#awayInput'); if (a) a.value = name; }
      toast('已改名为「' + name + '」（原「' + old + '」）');
      state.pending = false;
      runAnalysis();
      openTeam(name);
    } catch (e) {
      if (btn) { btn.disabled = false; btn.textContent = '保存'; }
      toast(e.message, true);
    }
  }

  async function saveTeamLeague(league) {
    const t = teamDetail;
    if (!t) return;
    try {
      await api('/api/team/league', { team: t.team, league: league });
      toast(league
        ? '已把「' + t.team + '」分配到「' + league + '」'
        : '已取消「' + t.team + '」的联赛归属');
      state.pending = false;
      runAnalysis();
      openTeam(t.team);
    } catch (e) {
      toast(e.message, true);
      openTeam(t.team);          // 失败时重新拉取，把下拉还原
    }
  }

  // ---------------------------------------------------------------- 设为对阵
  function setFixtureTeam(team, role) {
    if (!team) return;
    const p = state.params;
    const other = (cur, t) => (cur && cur !== t ? cur : (state.teams.find((x) => x !== t) || ''));
    if (role === 'home') {
      p.home = team;
      p.away = other(p.away, team);
    } else {
      p.away = team;
      p.home = other(p.home, team);
    }
    const h = $('#homeInput'), a = $('#awayInput');
    if (h) h.value = p.home;
    if (a) a.value = p.away;
    closeTeam();
    switchTab('analysis');
    state.pending = false;
    runAnalysis();
  }

  // ---------------------------------------------------------------- 改比赛
  function flipHt(ht) {
    const p = String(ht || '').split('-');
    return p.length === 2 ? p[1] + '-' + p[0] : '';
  }

  function cancelMatchEdit(i) {
    const row = $('#teamModalBody .td-fr.is-editing[data-i="' + i + '"]');
    if (row && teamDetail && teamDetail.recent[i]) {
      row.outerHTML = tdFrHtml(teamDetail.recent[i], i);
    }
  }

  function startMatchEdit(i) {
    if (!teamDetail || !teamDetail.recent || !teamDetail.recent[i]) return;
    $$('#teamModalBody .td-fr.is-editing').forEach((row) => {
      const k = Number(row.dataset.i);
      if (k !== i) cancelMatchEdit(k);
    });
    const row = $('#teamModalBody .td-fr[data-i="' + i + '"]');
    if (!row) return;
    row.outerHTML = tdFrForm(teamDetail.recent[i], i);
    const opp = $('#teamModalBody .td-fr.is-editing[data-i="' + i + '"] .td-me-opp');
    if (opp) opp.focus();
  }

  async function saveMatchEdit(i) {
    const t = teamDetail;
    const r = t && t.recent && t.recent[i];
    if (!r) return;
    const box = $('#teamModalBody .td-fr.is-editing[data-i="' + i + '"]');
    if (!box) return;
    const date = normDate(box.querySelector('.td-me-date').value);
    const venue = box.querySelector('.td-me-venue').value === 'A' ? 'A' : 'H';
    const opp = box.querySelector('.td-me-opp').value.trim();
    const gf = parseInt(box.querySelector('.td-me-gf').value, 10);
    const ga = parseInt(box.querySelector('.td-me-ga').value, 10);
    const hth = box.querySelector('.td-me-hth').value.trim();
    const hta = box.querySelector('.td-me-hta').value.trim();
    if (!date) { toast('日期不对，要 YYYY-MM-DD', true); return; }
    if (!opp) { toast('对手不能为空', true); return; }
    if (opp === t.team) { toast('对手不能是本队', true); return; }
    if (!(gf >= 0 && gf <= 30) || !(ga >= 0 && ga <= 30)) {
      toast('比分要在 0~30 之间', true);
      return;
    }
    let ht = '';
    if (hth !== '' || hta !== '') {
      const a = parseInt(hth, 10);
      const b = parseInt(hta, 10);
      if (!(a >= 0 && a <= 30) || !(b >= 0 && b <= 30)) {
        toast('半场比分两个数字都要填，0~30 之间', true);
        return;
      }
      if (a > gf || b > ga) { toast('半场比分不能大于全场比分', true); return; }
      ht = a + '-' + b;
    }
    const oldM = r.venue === 'H'
      ? { date: r.date, home: t.team, away: r.opp, hg: r.gf, ag: r.ga, ht: r.ht || '' }
      : { date: r.date, home: r.opp, away: t.team, hg: r.ga, ag: r.gf, ht: flipHt(r.ht) };
    const newM = venue === 'H'
      ? { date: date, home: t.team, away: opp, hg: gf, ag: ga, ht: ht }
      : { date: date, home: opp, away: t.team, hg: ga, ag: gf, ht: ht ? flipHt(ht) : '' };
    const same = oldM.date === newM.date && oldM.home === newM.home &&
      oldM.away === newM.away && oldM.hg === newM.hg && oldM.ag === newM.ag &&
      String(oldM.ht || '') === String(newM.ht || '');
    if (same) { cancelMatchEdit(i); return; }
    try {
      if (state.params.dataFile === MANUAL_KEY) {
        const k = state.matches.findIndex((m) =>
          String(m.date) === oldM.date && m.home === oldM.home && m.away === oldM.away &&
          Number(m.hg) === oldM.hg && Number(m.ag) === oldM.ag);
        if (k < 0) throw new Error('在录入列表里找不到这场，可能已经被改过');
        state.matches[k] = Object.assign({}, state.matches[k], newM);
        saveManual();
        renderManual();
        paintDatasetMeta(MANUAL_KEY);
        if (state.tab === 'data') renderManualData($('#view-data'));
        toast('已修改这场（本地录入）');
      } else {
        await api('/api/team/match', {
          dataFile: state.params.dataFile, old: oldM, new: newM,
        });
        refreshDatasets();
        toast('已修改这场，原文件已备份');
      }
      runAnalysis();
      openTeam(t.team);
    } catch (e) {
      toast(e.message, true);
    }
  }

  // ---------------------------------------------------------------- 补录比赛（以本队为中心）
  function tdFrAddForm() {
    return '<div class="td-fr is-adding">' +
      '<input class="td-me-date" type="date" value="' + todayISO() + '" title="日期">' +
      '<select class="td-me-venue" title="本队主/客">' +
        '<option value="H">主</option><option value="A">客</option></select>' +
      '<input class="td-me-opp" list="teamOptions" maxlength="24" spellcheck="false" ' +
        'placeholder="对手（可输入新队名）">' +
      '<span class="td-me-score" title="本队进球 - 对方进球">' +
        '<input class="td-me-gf" type="number" min="0" max="30" placeholder="?">' +
        '<span>-</span>' +
        '<input class="td-me-ga" type="number" min="0" max="30" placeholder="?">' +
      '</span>' +
      '<span class="td-me-ht" title="半场比分（可选）：本队 - 对方">半 ' +
        '<input class="td-me-hth" type="number" min="0" max="30" placeholder="—">' +
        '<span>-</span>' +
        '<input class="td-me-hta" type="number" min="0" max="30" placeholder="—">' +
      '</span>' +
      '<span class="td-me-actions">' +
        '<button class="td-me-save" data-add="1">保存</button>' +
        '<button class="td-me-cancel" data-add="1">取消</button>' +
      '</span>' +
    '</div>';
  }

  function startMatchAdd() {
    if (!teamDetail) return;
    $$('#teamModalBody .td-fr.is-editing').forEach((row) => cancelMatchEdit(Number(row.dataset.i)));
    const list = $('#teamModalBody .td-form');
    if (!list) return;
    let box = list.querySelector('.td-fr.is-adding');
    if (!box) {
      list.insertAdjacentHTML('beforeend', tdFrAddForm());
      box = list.querySelector('.td-fr.is-adding');
    }
    const opp = box && box.querySelector('.td-me-opp');
    if (opp) opp.focus();
  }

  function cancelMatchAdd() {
    const box = $('#teamModalBody .td-fr.is-adding');
    if (box) box.remove();
  }

  async function saveMatchAdd() {
    const t = teamDetail;
    const box = $('#teamModalBody .td-fr.is-adding');
    if (!t || !box) return;
    const date = normDate(box.querySelector('.td-me-date').value);
    const venue = box.querySelector('.td-me-venue').value === 'A' ? 'A' : 'H';
    const opp = box.querySelector('.td-me-opp').value.trim();
    const gf = parseInt(box.querySelector('.td-me-gf').value, 10);
    const ga = parseInt(box.querySelector('.td-me-ga').value, 10);
    const hth = box.querySelector('.td-me-hth').value.trim();
    const hta = box.querySelector('.td-me-hta').value.trim();
    if (!date) { toast('日期不对，要 YYYY-MM-DD', true); return; }
    if (!opp) { toast('对手不能为空', true); return; }
    if (opp === t.team) { toast('对手不能是本队', true); return; }
    if (!(gf >= 0 && gf <= 30) || !(ga >= 0 && ga <= 30)) {
      toast('比分要在 0~30 之间', true);
      return;
    }
    let ht = '';
    if (hth !== '' || hta !== '') {
      const a = parseInt(hth, 10);
      const b = parseInt(hta, 10);
      if (!(a >= 0 && a <= 30) || !(b >= 0 && b <= 30)) {
        toast('半场比分两个数字都要填，0~30 之间', true);
        return;
      }
      if (a > gf || b > ga) { toast('半场比分不能大于全场比分', true); return; }
      ht = a + '-' + b;
    }
    const m = venue === 'H'
      ? { date: date, home: t.team, away: opp, hg: gf, ag: ga, ht: ht }
      : { date: date, home: opp, away: t.team, hg: ga, ag: gf, ht: ht ? flipHt(ht) : '' };
    const btn = box.querySelector('.td-me-save');
    if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
    try {
      if (state.params.dataFile === MANUAL_KEY) {
        const dup = state.matches.some((x) => String(x.date) === m.date && x.home === m.home &&
          x.away === m.away && Number(x.hg) === m.hg && Number(x.ag) === m.ag);
        if (dup) throw new Error('这场已经在录入列表里了');
        state.matches.push(m);
        saveManual();
        renderManual();
        paintDatasetMeta(MANUAL_KEY);
        if (state.tab === 'data') renderManualData($('#view-data'));
        toast('已补录：' + m.date + ' ' + m.home + ' ' + m.hg + '-' + m.ag + ' ' + m.away + '（本地录入）');
      } else {
        await api('/api/match/add', {
          dataFile: state.params.dataFile, date: m.date, home: m.home, away: m.away,
          hg: m.hg, ag: m.ag, ht: m.ht || '',
        });
        refreshDatasets();
        toast('已补录：' + m.date + ' ' + m.home + ' ' + m.hg + '-' + m.ag + ' ' + m.away + '，原文件已备份');
      }
      runAnalysis();
      openTeam(t.team).then(startMatchAdd);   // 刷新球队卡，并继续展开一个空表单方便连录
    } catch (e) {
      if (btn) { btn.disabled = false; btn.textContent = '保存'; }
      toast(e.message, true);
    }
  }

  // ---------------------------------------------------------------- 相似队名合并
  function hintKey(a, b) {
    return [a, b].sort().join('|');
  }

  function ignoreHint(a, b) {
    state.hintHidden[hintKey(a, b)] = 1;
    renderNameNotice(state.result && state.result.meta);
  }

  function renderNameNotice(meta) {
    const box = $('#nameNotice');
    if (!box) return;
    const hints = ((meta && meta.nameHints) || [])
      .filter((h) => !state.hintHidden[hintKey(h.a, h.b)]);
    if (!hints.length) {
      box.hidden = true;
      box.innerHTML = '';
      return;
    }
    box.hidden = false;
    box.innerHTML =
      '<div class="mn-head"><span class="mn-ico">!</span>' +
        '<span>发现 <b>' + hints.length + '</b> 组疑似队名写错/重复（只是提醒，不会自动合并）：</span>' +
        '<button class="mn-all" data-mn-all="1">全部忽略</button></div>' +
      '<div class="mn-list">' + hints.map((h) =>
        '<div class="mn-pair">' +
          '<span class="mn-name">' + esc(h.a) + '</span>' +
          '<span class="mn-vs">↔</span>' +
          '<span class="mn-name">' + esc(h.b) + '</span>' +
          '<span class="mn-meta">' + h.aGames + ' 场 / ' + h.bGames + ' 场 · ' +
            esc(h.reason) + '</span>' +
          '<span class="mn-acts">' +
            '<button class="mn-merge" data-keep="' + esc(h.a) + '" data-drop="' + esc(h.b) + '" ' +
              'title="把「' + esc(h.b) + '」并入「' + esc(h.a) + '」">保留 ' + esc(h.a) + '</button>' +
            '<button class="mn-merge" data-keep="' + esc(h.b) + '" data-drop="' + esc(h.a) + '" ' +
              'title="把「' + esc(h.a) + '」并入「' + esc(h.b) + '」">保留 ' + esc(h.b) + '</button>' +
            '<button class="mn-skip" data-a="' + esc(h.a) + '" data-b="' + esc(h.b) + '">忽略</button>' +
          '</span>' +
        '</div>').join('') +
      '</div>';
  }

  async function mergeTeams(keep, drop) {
    if (!keep || !drop || keep === drop) return;
    const ok = window.confirm(
      '把「' + drop + '」的全部比赛并入「' + keep + '」？\n\n' +
      '· 合并后「' + drop + '」会从当前数据源里消失；\n' +
      '· 若两支队的比赛互相对上，那几场脏数据会被去掉；\n' +
      '· CSV 数据源会先自动备份，再改写。');
    if (!ok) return;
    try {
      let removed = 0;
      if (state.params.dataFile === MANUAL_KEY) {
        const next = [];
        let hit = 0;
        state.matches.forEach((m) => {
          if (m.home === drop) hit += 1;
          if (m.away === drop) hit += 1;
          const home = m.home === drop ? keep : m.home;
          const away = m.away === drop ? keep : m.away;
          if (home === away) { removed += 1; return; }
          next.push({ date: m.date, home: home, away: away, hg: m.hg, ag: m.ag, ht: m.ht || '' });
        });
        if (!hit) throw new Error('录入列表里没有「' + drop + '」的比赛');
        if (next.length < 10) {
          throw new Error('合并后只剩 ' + next.length + ' 场，不够建模（至少 10 场）');
        }
        state.matches = next;
        saveManual();
        renderManual();
        paintDatasetMeta(MANUAL_KEY);
        if (state.tab === 'data') renderManualData($('#view-data'));
      } else {
        const r = await api('/api/team/merge', {
          dataFile: state.params.dataFile, keep: keep, drop: drop,
        });
        removed = r.removed || 0;
        refreshDatasets();
      }
      toast('已合并「' + drop + '」→「' + keep + '」' +
        (removed ? '，去掉 ' + removed + ' 场自己打自己的脏数据' : ''));
      runAnalysis();
      if (teamDetail) openTeam(keep);
    } catch (e) {
      toast(e.message, true);
    }
  }

  // ---------------------------------------------------------------- 数据页
  function renderManualData(el) {
    const ms = state.matches;
    if (!ms.length) {
      el.innerHTML = '<div class="empty"><span class="big">✎</span>' +
        '<div>还没有录入对阵</div>' +
        '<div style="font-size:12px">在左侧「录入对阵」里粘贴比赛，每行一场</div></div>';
      return;
    }
    const sorted = ms.slice().sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
    const htN = ms.filter((m) => m.ht).length;
    const rows = sorted.slice(-80).reverse().map((m) => {
      const res = m.hg > m.ag
        ? '<span style="color:var(--green-2)">主胜</span>'
        : m.hg === m.ag ? '<span style="color:var(--text-3)">平</span>'
          : '<span style="color:var(--blue-2)">客胜</span>';
      return '<tr><td class="mono dim">' + esc(m.date) + '</td>' +
        '<td class="strong">' + esc(m.home) + '</td>' +
        '<td class="mono" style="text-align:center">' + m.hg + ' - ' + m.ag + '</td>' +
        '<td class="strong">' + esc(m.away) + '</td>' +
        '<td class="mono dim" style="text-align:center">' + (m.ht ? esc(m.ht) : '—') + '</td>' +
        '<td>' + res + '</td></tr>';
    }).join('');
    el.innerHTML = '<div class="kpis span-12" style="margin-bottom:14px">' +
      '<div class="kpi"><div class="k">录入场次</div><div class="v">' + ms.length +
        '</div><div class="s">存在浏览器本地</div></div>' +
      '<div class="kpi"><div class="k">球队数</div><div class="v">' + manualTeamCount() +
        '</div><div class="s">从比赛自动统计</div></div>' +
      '<div class="kpi green"><div class="k">日期范围</div><div class="v" style="font-size:13px">' +
        esc(sorted[0].date) + '</div><div class="s">→ ' + esc(sorted[sorted.length - 1].date) + '</div></div>' +
      '<div class="kpi gold"><div class="k">半衰期</div><div class="v">' + state.params.halfLife +
        ' 天</div><div class="s">越近权重越高</div></div>' +
      '</div>' +
      card('录入的比分', '按时间倒序 · 最近 ' + Math.min(ms.length, 80) + ' 场' +
        (htN ? ' · ' + htN + ' 场带半场比分' : ' · 半场比分可选'),
        '<div class="table-wrap"><table class="data">' +
        '<thead><tr><th>日期</th><th>主队</th><th style="text-align:center">比分</th><th>客队</th>' +
        '<th style="text-align:center">半场</th><th>结果</th></tr></thead>' +
        '<tbody>' + rows + '</tbody></table></div>', 'span-12');
  }

  async function renderData(force) {
    const key = state.params.dataFile;
    const el = $('#view-data');
    if (key === MANUAL_KEY) {
      renderManualData(el);
      return;
    }
    if (!force && state.dataKey === key && state.dataHtml) return;
    el.innerHTML = '<div class="skeleton" style="height:220px"></div>';
    try {
      const [pv, hp] = await Promise.all([
        api('/api/preview?file=' + encodeURIComponent(key)),
        api('/api/health?file=' + encodeURIComponent(key)),
      ]);
      const rows = pv.rows.map((r) => {
        const res = r.hg > r.ag
          ? '<span style="color:var(--green-2)">主胜</span>'
          : r.hg === r.ag ? '<span style="color:var(--text-3)">平</span>'
            : '<span style="color:var(--blue-2)">客胜</span>';
        return '<tr><td class="mono dim">' + r.date + '</td>' +
          '<td class="strong">' + esc(r.home) + '</td>' +
          '<td class="mono" style="text-align:center">' + r.hg + ' - ' + r.ag + '</td>' +
          '<td class="strong">' + esc(r.away) + '</td>' +
          '<td class="mono dim" style="text-align:center">' + (r.ht ? esc(r.ht) : '—') + '</td>' +
          '<td>' + res + '</td></tr>';
      }).join('');

      // ---- 数据体检：致命问题（红）与提示信息（金）分开列 ----
      const issues = [];
      if (hp.dups) {
        issues.push(['red', '重复场', '有 ' + hp.dups + ' 场日期、对阵、比分完全相同的记录']);
      }
      hp.conflicts.forEach((c) => {
        issues.push(['red', '疑似误录', c.date + ' ' + esc(c.home) + ' vs ' + esc(c.away) +
          ' 同一天录了两个比分（' + c.a + ' / ' + c.b + '）']);
      });
      hp.future.forEach((f) => {
        issues.push(['gold', '未来日期', f.date + ' ' + esc(f.home) + ' vs ' + esc(f.away) +
          '（' + f.score + '）还没到比赛日']);
      });
      hp.abnormal.forEach((a) => {
        issues.push(['gold', '异常比分', a.date + ' ' + esc(a.home) + ' vs ' + esc(a.away) +
          ' · ' + a.score + '，单队进球异常偏高']);
      });
      hp.nearNames.forEach((n) => {
        issues.push(['gold', '疑似同队', esc(n.a) + '（' + n.aGames + ' 场）与 ' + esc(n.b) +
          '（' + n.bGames + ' 场）' + esc(n.reason) + ' · 打开球队卡可合并']);
      });
      const health = (issues.length
        ? '<div class="health-list">' + issues.map((it) =>
            '<div class="health-row"><span class="pill ' + it[0] + '">' + it[1] + '</span>' +
            '<span>' + it[2] + '</span></div>').join('') + '</div>'
        : '<div class="health-ok">✓ 没有发现重复、冲突或异常记录</div>') +
        '<p class="card-note" style="margin:10px 0 0">' +
        (hp.sparse.n
          ? '样本提示：' + hp.sparse.n + ' / ' + hp.sparse.total + ' 支球队不足 ' +
            hp.sparse.threshold + ' 场，模型对它们的估计会向联赛平均收缩。'
          : '每支球队样本都在 ' + hp.sparse.threshold + ' 场以上，模型估计比较稳定。') +
        '</p>';

      const bk = hp.backups;
      const backups = '<div class="health-row"><span class="pill">已存</span>' +
        '<span>' + (bk.count
          ? '<b>' + bk.count + '</b> 份自动备份 · ' + bk.mb + ' MB · 最早 ' + bk.oldest +
            ' · 最新 ' + bk.latest
          : '还没有备份（每次写库前会自动备份一份）') + '</span>' +
        (bk.count > 12
          ? '<button class="btn mini" id="bakClean" style="margin-left:auto">归档旧备份</button>'
          : '') + '</div>' +
        '<p class="card-note" style="margin:10px 0 0">备份保存在「数据」目录；' +
        '归档只保留最近 12 份，其余移入回收站（可找回）。</p>';

      el.innerHTML = '<div class="kpis span-12" style="margin-bottom:14px">' +
        '<div class="kpi"><div class="k">总场次</div><div class="v">' + pv.total +
          '</div><div class="s">' + esc(pv.file) + '</div></div>' +
        '<div class="kpi"><div class="k">球队数</div><div class="v">' + hp.teams +
          '</div><div class="s">' + hp.from + ' → ' + hp.to + '</div></div>' +
        '<div class="kpi green"><div class="k">半场覆盖</div><div class="v">' +
          Math.round(hp.ht.pct * 100) + '%</div><div class="s">' + hp.ht.n +
          ' 场带半场比分</div></div>' +
        '<div class="kpi gold"><div class="k">样本薄的球队</div><div class="v">' + hp.sparse.n +
          '</div><div class="s">不足 ' + hp.sparse.threshold + ' 场 · 共 ' + hp.sparse.total +
          ' 队</div></div>' +
        '</div>' +
        card('数据体检', '录入质量自动检查', health, 'span-6') +
        card('备份与维护', '每次写库前自动备份', backups, 'span-6') +
        card('最近 ' + pv.rows.length + ' 场比分', '按时间倒序',
          '<div class="table-wrap"><table class="data">' +
          '<thead><tr><th>日期</th><th>主队</th><th style="text-align:center">比分</th><th>客队</th>' +
          '<th style="text-align:center">半场</th><th>结果</th></tr></thead>' +
          '<tbody>' + rows + '</tbody></table></div>', 'span-12');
      state.dataHtml = el.innerHTML;
      state.dataKey = key;
    } catch (e) {
      el.innerHTML = '<div class="error-box">' + esc(e.message) + '</div>';
    }
  }

  // 旧备份归档：只留最近 12 份，其余移入回收站（不删除，可恢复）
  async function archiveBackups() {
    if (!confirm('只保留最近 12 份备份，其余移入「数据/回收站」（可找回）。继续？')) return;
    try {
      const r = await api('/api/health/cleanup', { keep: 12 });
      toast(r.moved
        ? '已归档 ' + r.moved + ' 份旧备份 → ' + r.dir + '（保留最近 ' + r.kept + ' 份）'
        : '备份不多（' + r.kept + ' 份），不需要归档');
      renderData(true);
    } catch (e) {
      toast('归档失败：' + e.message, true);
    }
  }

  // ---------------------------------------------------------------- 模型评测中心
  // 模型卡 / 统计评测（Bootstrap CI + Diebold-Mariano + ECE + 可靠度 + 月度稳定性）/
  // 漂移监控 / 模型版本注册中心（Champion）；以及保留的逐场明细回测。
  const evalState = {
    card: null, benchmark: null, drift: null, registry: null,
    busy: Object.create(null),
  };

  function evalPlaceholder(msg) {
    return '<div class="empty" style="padding:22px 10px"><div>' + esc(msg) + '</div></div>';
  }

  function evalRequest(extra) {
    const req = {
      dataFile: state.params.dataFile,
      halfLife: state.params.halfLife,
      ridge: state.params.ridge,
    };
    if (state.params.dataFile === MANUAL_KEY) {
      if ((state.matches || []).length < 30) {
        throw new Error('评测至少需要 30 场（现在 ' + (state.matches || []).length + ' 场）');
      }
      req.matches = state.matches;
    }
    return Object.assign(req, extra || {});
  }

  function evalMaxTests() {
    const el = $('#evalMax');
    const raw = parseInt(el ? el.value : '', 10);
    return Math.max(20, Math.min(150, isFinite(raw) ? raw : 150));
  }

  function renderBacktestShell() {
    const el = $('#view-backtest');
    el.innerHTML =
      '<div class="toolbar">' +
        '<div class="field"><label>评测场次（20~150，自动取最早可行起点）</label>' +
          '<input id="evalMax" type="number" min="20" max="150" step="10" value="150" style="width:120px"></div>' +
        '<button class="btn" id="evalRun">运行统计评测</button>' +
        '<button class="btn ghost" id="driftRun">刷新漂移监控</button>' +
        '<button class="btn ghost" id="evalRefresh">刷新模型卡 / 注册表</button>' +
        '<span class="card-note" style="margin-left:auto">评测中心：统计显著性 + 参数不确定性 + 漂移监控 + 版本治理；时间前向逐场重训，无未来信息</span>' +
      '</div>' +
      card('模型卡', '当前拟合模型的结构 / 超参 / 参数不确定性 / 叠加层',
        '<div id="mcBody">' + evalPlaceholder('读取模型卡…') + '</div>', 'span-12') +
      card('统计评测', '95% Bootstrap 置信区间 · Diebold-Mariano 检验 · ECE / 可靠度 / 月度稳定性',
        '<div id="benchBody">' + evalPlaceholder('点击「运行统计评测」计算（首次约 3 秒，10 分钟内缓存）') + '</div>', 'span-12') +
      card('漂移监控', '数据时效 / 分布偏移 / 性能漂移 / 校准漂移 · 只提示复核不改模型',
        '<div id="driftBody">' + evalPlaceholder('点击「刷新漂移监控」检查（复用统计评测缓存）') + '</div>', 'span-12') +
      card('模型版本注册中心', '版本快照 + Champion 标记 · 本地 数据/模型注册表.json',
        '<div id="regBody">' + evalPlaceholder('读取注册表…') + '</div>', 'span-12') +
      '<div class="toolbar" style="margin-top:14px">' +
        '<div class="field"><label>逐场回测 · 起始日期（留空 = 最后 1/4 场）</label>' +
          '<input id="btStart" placeholder="YYYY-MM-DD" style="width:150px"></div>' +
        '<div class="field"><label>回测场次（留出期内均匀抽样）</label>' +
          '<input id="btMax" type="number" min="10" max="300" step="10" value="50" style="width:100px"></div>' +
        '<button class="btn ghost" id="btRun">开始逐场回测</button>' +
        '<span class="card-note" style="margin-left:auto">逐场只用「该场之前」的数据重训，无未来信息泄漏；默认 50 场在留出期内按时间均匀抽样</span>' +
      '</div>' +
      '<div id="btBody"><div class="empty"><span class="big">↻</span>' +
        '<div>点击「开始逐场回测」查看逐场比分 / 概率校准明细</div>' +
        '<div style="font-size:11.5px">场次越多耗时越长，建议先跑 50 场；抽样覆盖整个留出期</div></div></div>';

    $('#btRun').addEventListener('click', runBacktest);
    $('#evalRun').addEventListener('click', runModelBenchmark);
    $('#driftRun').addEventListener('click', runModelDrift);
    $('#evalRefresh').addEventListener('click', () => { loadModelCard(); loadRegistry(); });
    loadModelCard();
    loadRegistry();
  }

  async function loadModelCard() {
    const box = $('#mcBody');
    if (!box || evalState.busy.card) return;
    let req;
    try { req = evalRequest(); } catch (e) {
      box.innerHTML = '<div class="error-box">' + esc(e.message) + '</div>';
      return;
    }
    evalState.busy.card = true;
    box.innerHTML = evalPlaceholder('读取模型卡…');
    try {
      const d = await api('/api/model/card', req, { timeout: 60000 });
      evalState.card = d;
      if ($('#mcBody')) renderModelCard(d);
    } catch (e) {
      if ($('#mcBody')) $('#mcBody').innerHTML = '<div class="error-box">' + esc(e.message) + '</div>';
    } finally {
      evalState.busy.card = false;
    }
  }

  function renderModelCard(d) {
    const box = $('#mcBody');
    if (!box) return;
    const s = d.structure || {}, hp = d.hyperparams || {}, un = d.uncertainty || {};
    const ps = un.paramSe || {};
    const ex = d.experts || {};
    const uncTeams = (arr) => (arr && arr.length)
      ? arr.map((x) => '<span class="pill">' + esc(x.team) + ' <b>' + num(x.se, 3) + '</b></span>').join(' ')
      : '<span class="card-note">—</span>';
    box.innerHTML = '<div class="metric-grid">' +
      '<div class="metric"><div class="k">数据</div><div class="v">' + (d.dataMatches || 0) + ' 场</div>' +
        '<div class="s">' + (d.dataTeams || 0) + ' 队 · ' + esc(d.dataFrom || '—') + ' → ' + esc(d.dataTo || '—') + '</div></div>' +
      '<div class="metric"><div class="k">联赛场均</div><div class="v">' + num(s.leagueAvg, 2) + '</div>' +
        '<div class="s">主场优势 ×' + num(s.homeAdvMult, 3) + ' · ρ ' + num(s.rho, 3) + ' · 平局校准 ×' + num(s.drawBoost, 2) + '</div></div>' +
      '<div class="metric"><div class="k">超参</div><div class="v">' + num(hp.halfLife, 0) + 'd</div>' +
        '<div class="s">半衰期 · ridge ' + num(hp.ridge, 2) + ' · ' + (hp.homeAwaySplit ? '主客拆分开' : '主客拆分关') + '</div></div>' +
      '<div class="metric"><div class="k">对数似然</div><div class="v">' + num(s.loglik, 2) + '</div>' +
        '<div class="s">拟合 ' + esc(s.fittedAt || '—') + '</div></div>' +
      '<div class="metric"><div class="k">参数标准误</div><div class="v">' + num(ps.avgAttack, 3) + '</div>' +
        '<div class="s">μ ' + num(ps.mu, 4) + ' · 主优 ' + num(ps.home_adv, 4) + ' · 防守 ' + num(ps.avgDefense, 3) + '</div></div>' +
      '<div class="metric ' + (ex.trained ? 'good' : 'warn') + '"><div class="k">叠加层</div><div class="v">' +
        (ex.trained ? '专家已训练' : '专家未训练') + '</div>' +
        '<div class="s">AI 融合层 ' + (ex.aiTrained ? '已训练' : '未训练') + ' · ' + esc(ex.trainedAt || '—') + '</div></div>' +
      '</div>' +
      '<div class="health-list">' +
        '<div class="health-row"><span class="pill">进攻参数最不确定</span><span>' + uncTeams(un.mostUncertainAttack) + '</span></div>' +
        '<div class="health-row"><span class="pill">防守参数最不确定</span><span>' + uncTeams(un.mostUncertainDefense) + '</span></div>' +
      '</div>' +
      '<p class="card-note" style="margin:10px 0 0">' + esc(un.note || d.note || '') + '</p>';
  }

  async function runModelBenchmark() {
    const btn = $('#evalRun');
    const box = $('#benchBody');
    if (!box || evalState.busy.bench) return;
    let req;
    try { req = evalRequest({ maxTests: evalMaxTests() }); } catch (e) { toast(e.message, true); return; }
    evalState.busy.bench = true;
    if (btn) { btn.disabled = true; btn.textContent = '评测中…'; }
    box.innerHTML = evalPlaceholder('正在逐场重训并做 Bootstrap / Diebold-Mariano 检验，请稍候…');
    try {
      const d = await api('/api/model/benchmark', req, { timeout: 180000 });
      evalState.benchmark = d;
      if ($('#benchBody')) renderModelBenchmark(d);
      toast('统计评测完成：' + d.n + ' 场，p = ' + num(d.significance && d.significance.pValue, 4));
    } catch (e) {
      if ($('#benchBody')) $('#benchBody').innerHTML = '<div class="error-box">' + esc(e.message) + '</div>';
      toast(e.message, true);
    } finally {
      evalState.busy.bench = false;
      if (btn) { btn.disabled = false; btn.textContent = '运行统计评测'; }
    }
  }

  function renderModelBenchmark(d) {
    const box = $('#benchBody');
    if (!box) return;
    const m = d.metrics || {};
    const ci = d.ci95 || {};
    const sig = d.significance || {};
    const rel = d.reliability || {};
    const st = d.stability || {};
    const imp = (m.improvement || 0) * 100;
    const ciP = (x) => (x && x.low != null) ? pct(x.low, 0) + ' ~ ' + pct(x.high, 0) : '—';
    const ciN = (x) => (x && x.low != null) ? num(x.low, 3) + ' ~ ' + num(x.high, 3) : '—';
    const sigOk = !!sig.significant;
    const sigBetter = sig.better === 'model';
    const sigCls = sigOk ? (sigBetter ? 'green' : 'red') : 'gold';
    const sigLabel = sigOk ? (sigBetter ? '显著优于基准' : '显著劣于基准') : '差异不显著';

    const metrics = '<div class="metric-grid">' +
      '<div class="metric ' + (imp > 0 ? 'good' : 'bad') + '"><div class="k">1X2 对数损失</div>' +
        '<div class="v">' + num(m.ll1x2, 4) + '</div>' +
        '<div class="s">基准 ' + num(m.llBase, 4) + ' · 改善 ' + signed(imp, 2) + '% · 95% CI ' + ciN(ci.ll1x2) + '</div></div>' +
      '<div class="metric ' + (m.acc1x2 >= 0.5 ? 'good' : 'warn') + '"><div class="k">1X2 命中率</div>' +
        '<div class="v">' + pct(m.acc1x2) + '</div>' +
        '<div class="s">95% CI ' + ciP(ci.acc1x2) + '</div></div>' +
      '<div class="metric ' + ((m.ece1x2 != null && m.ece1x2 < 0.08) ? 'good' : 'warn') + '"><div class="k">ECE 校准误差</div>' +
        '<div class="v">' + num(m.ece1x2, 4) + '</div>' +
        '<div class="s">越小越好 · 10 个置信度桶</div></div>' +
      '<div class="metric"><div class="k">Brier 分数</div><div class="v">' + num(m.brier1x2, 4) + '</div>' +
        '<div class="s">95% CI ' + ciN(ci.brier1x2) + '</div></div>' +
      '<div class="metric ' + (m.accOU >= 0.5 ? 'good' : 'warn') + '"><div class="k">大小球命中</div>' +
        '<div class="v">' + pct(m.accOU) + '</div>' +
        '<div class="s">llOU ' + num(m.llOU, 4) + ' · 95% CI ' + ciN(ci.llOU) + '</div></div>' +
      '<div class="metric"><div class="k">双方进球 / 让球</div><div class="v">' + pct(m.accBtts) + ' / ' + pct(m.accHcap) + '</div>' +
        '<div class="s">比分 Top1 ' + pct(m.accScore1) + ' · Top3 ' + pct(m.accScore3) + '</div></div>' +
      '<div class="metric"><div class="k">评测样本</div><div class="v">' + (d.n || 0) + ' 场</div>' +
        '<div class="s">' + esc(d.startDate || '—') + ' → ' + esc(d.endDate || '—') + '</div></div>' +
      '<div class="metric"><div class="k">耗时</div><div class="v">' + ((d.elapsedMs || 0) / 1000).toFixed(1) + 's</div>' +
        '<div class="s">' + (d.cached ? '命中缓存' : '实时计算') + ' · 模型版本 v' + esc(String(d.modelVersion || '')) + '</div></div>' +
      '</div>';

    const sigBlock = '<div class="eval-sig">' +
      '<div class="eval-sig-head"><span class="pill ' + sigCls + '">' + sigLabel + '</span>' +
        '<b>Diebold-Mariano 检验</b><span class="card-note">对比 ' + esc(sig.benchmark || '固定基准') + '</span></div>' +
      '<div class="eval-sig-body">平均损失差 <b>' + num(sig.meanDiff, 4) + '</b>（负值 = 模型更好） · ' +
        '统计量 <b>' + num(sig.dmStat, 3) + '</b> · p 值 <b>' + num(sig.pValue, 4) + '</b> · ' +
        'Newey-West lag ' + esc(String(sig.lag != null ? sig.lag : '—')) + ' · ' +
        (sigOk ? 'p &lt; 0.05，在回测窗口内' + (sigBetter ? '模型显著优于基准' : '基准显著优于模型')
          : '未达统计显著（p ≥ 0.05 或样本不足）') + '</div></div>';

    const relNames = [['home', '主胜'], ['draw', '平局'], ['away', '客胜'], ['over25', '大 2.5 球'], ['btts', '双方进球']];
    const relRows = relNames.map(([k, name]) => {
      const r = rel[k];
      if (!r) return '';
      const dv = r.diff || 0;
      const cls = Math.abs(dv) < 0.06 ? 'pos' : (Math.abs(dv) > 0.12 ? 'neg' : '');
      return '<tr><td class="strong">' + name + '</td>' +
        '<td class="mono dim">' + (r.n == null ? '—' : r.n) + '</td>' +
        '<td class="mono">' + pct(r.predicted) + '</td>' +
        '<td class="mono strong">' + pct(r.actual) + '</td>' +
        '<td class="mono ' + cls + '">' + (dv >= 0 ? '+' : '') + (dv * 100).toFixed(1) + ' pp</td></tr>';
    }).join('');
    const eceRows = (d.eceBuckets || []).map((b) =>
      '<tr><td class="mono">' + esc(b.label) + '</td><td class="mono">' + b.n + '</td>' +
      '<td class="mono">' + pct(b.confidence) + '</td><td class="mono strong">' + pct(b.accuracy) + '</td>' +
      '<td class="mono ' + (Math.abs(b.gap) < 0.08 ? 'pos' : 'neg') + '">' +
        (b.gap >= 0 ? '+' : '') + (b.gap * 100).toFixed(1) + ' pp</td></tr>').join('');
    const monRows = (d.monthly || []).map((x) =>
      '<tr><td class="mono strong">' + esc(x.month) + '</td><td class="mono">' + x.n + '</td>' +
      '<td class="mono strong">' + num(x.ll1x2, 4) + '</td><td class="mono">' + pct(x.acc1x2) + '</td>' +
      '<td class="mono">' + num(x.brier1x2, 4) + '</td><td class="mono">' + num(x.llOU, 4) + '</td>' +
      '<td class="mono">' + pct(x.accOU) + '</td><td class="mono">' + pct(x.accBtts) + '</td></tr>').join('');
    const stab = '<p class="card-note" style="margin:10px 0 0">覆盖 ' + (st.months || 0) +
      ' 个月：月度对数损失 ' + num(st.ll1x2Min, 4) + ' ~ ' + num(st.ll1x2Max, 4) +
      '（标准差 ' + num(st.ll1x2Std, 4) + '），月命中率 ' + pct(st.acc1x2Min, 0) + ' ~ ' + pct(st.acc1x2Max, 0) +
      '；最新月份 ' + esc(st.latestMonth || '—') + '。</p>';

    box.innerHTML = metrics + sigBlock +
      '<div class="eval-cols">' +
        '<div><div class="eval-sub-title">可靠度（预测均值 vs 实际频率）</div>' +
          '<div class="table-wrap"><table class="data">' +
          '<thead><tr><th>指标</th><th>场次</th><th>预测均值</th><th>实际频率</th><th>偏差</th></tr></thead>' +
          '<tbody>' + relRows + '</tbody></table></div></div>' +
        '<div><div class="eval-sub-title">ECE 校准分桶</div>' +
          '<div class="table-wrap"><table class="data">' +
          '<thead><tr><th>置信度桶</th><th>场次</th><th>平均置信度</th><th>实际命中</th><th>偏差</th></tr></thead>' +
          '<tbody>' + (eceRows || '<tr><td colspan="5" class="dim">暂无</td></tr>') + '</tbody></table></div></div>' +
      '</div>' +
      '<div class="eval-sub-title" style="margin-top:14px">月度稳定性</div>' +
      '<div class="table-wrap"><table class="data">' +
      '<thead><tr><th>月份</th><th>场次</th><th>1X2 对数损失</th><th>1X2 命中</th><th>Brier</th><th>O/U 对数损失</th><th>大小球命中</th><th>BTTS 命中</th></tr></thead>' +
      '<tbody>' + (monRows || '<tr><td colspan="8" class="dim">暂无</td></tr>') + '</tbody></table></div>' +
      stab +
      '<p class="card-note" style="margin:10px 0 0">' + esc(d.note || '') + '</p>';
  }

  async function runModelDrift() {
    const btn = $('#driftRun');
    const box = $('#driftBody');
    if (!box || evalState.busy.drift) return;
    let req;
    try { req = evalRequest({ maxTests: evalMaxTests() }); } catch (e) { toast(e.message, true); return; }
    evalState.busy.drift = true;
    if (btn) { btn.disabled = true; btn.textContent = '检查中…'; }
    box.innerHTML = evalPlaceholder('正在检查数据时效、分布偏移、性能与校准漂移…');
    try {
      const d = await api('/api/model/drift', req, { timeout: 180000 });
      evalState.drift = d;
      if ($('#driftBody')) renderModelDrift(d);
      toast('漂移检查完成：' + ((d.status && d.status.label) || '—'));
    } catch (e) {
      if ($('#driftBody')) $('#driftBody').innerHTML = '<div class="error-box">' + esc(e.message) + '</div>';
      toast(e.message, true);
    } finally {
      evalState.busy.drift = false;
      if (btn) { btn.disabled = false; btn.textContent = '刷新漂移监控'; }
    }
  }

  function renderModelDrift(d) {
    const box = $('#driftBody');
    if (!box) return;
    const st = d.status || {};
    const dt = d.data || {};
    const dd = d.dataDrift || {};
    const pf = d.performance || {};
    const pd = pf.perfDrift || null;
    const levelCls = st.level === 'critical' ? 'red' : (st.level === 'warn' ? 'gold' : 'green');
    const levelLabel = st.label || (st.level === 'critical' ? '预警' : st.level === 'warn' ? '关注' : '健康');
    const alerts = d.alerts || [];
    const alertHtml = alerts.length
      ? '<div class="health-list">' + alerts.map((a) =>
          '<div class="health-row"><span class="pill ' + (a.level === 'critical' ? 'red' : 'gold') + '">' +
            esc(a.title || a.code) + '</span><span>' + esc(a.detail || '') + '</span></div>').join('') + '</div>'
      : '<div class="health-ok">✓ 没有发现漂移告警：数据时效、分布与模型表现均在阈值内</div>';
    let maxCalib = null;
    if (pf.reliability) {
      Object.keys(pf.reliability).forEach((k) => {
        const r = pf.reliability[k];
        if (r && r.diff != null) maxCalib = Math.max(maxCalib == null ? 0 : maxCalib, Math.abs(r.diff));
      });
    }
    const daysCls = (dt.lastMatchDaysAgo != null && dt.lastMatchDaysAgo > 30) ? 'bad'
      : (dt.lastMatchDaysAgo != null && dt.lastMatchDaysAgo > 14) ? 'warn' : 'good';
    const metrics = '<div class="metric-grid">' +
      '<div class="metric ' + daysCls + '"><div class="k">最近比赛</div><div class="v">' +
        (dt.lastMatchDaysAgo == null ? '—' : dt.lastMatchDaysAgo + ' 天前') + '</div>' +
        '<div class="s">' + esc(dt.endDate || '—') + '</div></div>' +
      '<div class="metric"><div class="k">数据规模</div><div class="v">' + (dt.n || 0) + ' 场</div>' +
        '<div class="s">' + (dt.teams || 0) + ' 队 · ' + esc(dt.startDate || '—') + ' → ' + esc(dt.endDate || '—') + '</div></div>' +
      '<div class="metric"><div class="k">数据指纹</div><div class="v" style="font-size:15px">' + esc(dt.fingerprint || '—') +
        '</div><div class="s">SHA-256 前 16 位</div></div>' +
      '<div class="metric"><div class="k">场均进球偏移</div><div class="v">' + signed(dd.goalsShift, 2) + '</div>' +
        '<div class="s">全量 ' + num(dt.avgGoals, 2) + ' · 最近 ' + (dd.window || 0) + ' 场 ' + num(dt.recentAvgGoals, 2) + '</div></div>' +
      '<div class="metric"><div class="k">主胜率偏移</div><div class="v">' + signed((dd.homeRateShift || 0) * 100, 1) + ' pp</div>' +
        '<div class="s">全量 ' + pct(dt.homeRate) + ' · 最近 ' + pct(dt.recentHomeRate) + '</div></div>' +
      '<div class="metric"><div class="k">性能漂移（最新月）</div><div class="v">' +
        (pd ? signed(pd.delta, 3) : '—') + '</div>' +
        '<div class="s">' + (pd ? esc(pd.month) + ' LL ' + num(pd.latestLL, 4) + ' vs 此前 ' + num(pd.baselineLL, 4) : '无可用评测') + '</div></div>' +
      '<div class="metric"><div class="k">最大校准偏差</div><div class="v">' +
        (maxCalib == null ? '—' : (maxCalib * 100).toFixed(1) + ' pp') + '</div>' +
        '<div class="s">5 项可靠度 |实际 − 预测|</div></div>' +
      '<div class="metric ' + (st.level === 'ok' ? 'good' : st.level === 'critical' ? 'bad' : 'warn') + '">' +
        '<div class="k">总体状态</div><div class="v">' + esc(levelLabel) + '</div>' +
        '<div class="s">' + alerts.length + ' 条告警 · 只提示复核</div></div>' +
      '</div>';
    box.innerHTML = '<div class="health-row" style="border-bottom:none;padding-top:0">' +
        '<span class="pill ' + levelCls + '">● ' + esc(levelLabel) + '</span>' +
        '<span class="card-note">评测样本 ' +
          (pf.available ? (pf.n + ' 场（' + (pf.startDate || '') + ' → ' + (pf.endDate || '') + '）') : '暂无') +
          ' · 检查时间 ' + esc(d.generatedAt || '—') + '</span></div>' +
      metrics + alertHtml +
      '<p class="card-note" style="margin:10px 0 0">' + esc(d.note || '漂移监控只提示复核，不会自动改动模型或数据。') + '</p>';
  }

  async function loadRegistry() {
    const box = $('#regBody');
    if (!box || evalState.busy.registry) return;
    evalState.busy.registry = true;
    box.innerHTML = evalPlaceholder('读取注册表…');
    try {
      const d = await api('/api/model/registry');
      evalState.registry = d;
      if ($('#regBody')) renderRegistry(d);
    } catch (e) {
      if ($('#regBody')) $('#regBody').innerHTML = '<div class="error-box">' + esc(e.message) + '</div>';
    } finally {
      evalState.busy.registry = false;
    }
  }

  function renderRegistry(d) {
    const box = $('#regBody');
    if (!box) return;
    const versions = (d.registry && d.registry.versions) || [];
    const rows = versions.slice().reverse().map((v) => {
      const m = v.metrics || {};
      const sig = v.significance || {};
      const p = v.params || {};
      const sigTxt = sig.significant
        ? (sig.better === 'model' ? '显著优于基准' : '显著劣于基准')
        : '不显著';
      const sigCls = sig.significant ? (sig.better === 'model' ? 'green' : 'red') : 'gold';
      const isChamp = !!v.champion;
      return '<tr>' +
        '<td><div class="strong">' + esc(v.label || v.id) +
          (isChamp ? ' <span class="pill green">Champion</span>' : '') + '</div>' +
          (v.notes ? '<div class="dim">' + esc(v.notes) + '</div>' : '') +
          '<div class="dim mono">' + esc(v.id || '') + ' · ' + esc(v.createdAt || '') + '</div></td>' +
        '<td class="mono">' + num(p.halfLife, 0) + 'd / ' + num(p.ridge, 2) +
          '<div class="dim">ρ ' + num(p.rho, 3) + ' · ' + num(p.nMatches, 0) + ' 场</div></td>' +
        '<td class="mono strong">' + num(m.ll1x2, 4) +
          '<div class="dim">命中 ' + pct(m.acc1x2) + ' · ECE ' + num(m.ece1x2, 3) + '</div></td>' +
        '<td class="mono">' + signed((m.improvement || 0) * 100, 2) + '%' +
          '<div class="dim">n ' + (v.benchmarkN || m.n || '—') + '</div></td>' +
        '<td><span class="pill ' + sigCls + '">' + sigTxt + '</span>' +
          '<div class="dim mono">p ' + num(sig.pValue, 4) + '</div></td>' +
        '<td class="mono dim">' + esc(v.fingerprint || '—') + '</td>' +
        '<td>' +
          '<button class="rf-btn" type="button" data-reg-champ="' + esc(v.id) + '"' +
            (isChamp ? ' disabled' : '') + '>设为 Champion</button> ' +
          '<button class="rf-btn" type="button" data-reg-del="' + esc(v.id) + '">删除</button>' +
        '</td></tr>';
    }).join('');
    box.innerHTML =
      '<div class="toolbar" style="margin:0 0 12px;padding:10px 12px">' +
        '<div class="field" style="flex:1;min-width:180px"><label>登记说明（可选，当前模型 + 参数）</label>' +
          '<input id="regLabel" maxlength="60" placeholder="例如：基线 halfLife=120 ridge=0.16" style="width:100%"></div>' +
        '<button class="btn" id="regAdd">登记当前模型快照</button>' +
        '<span class="card-note" style="margin-left:auto">共 ' + (d.count || 0) + ' 个版本 · Champion ' +
          esc((d.champion && d.champion.label) || d.championId || '（无）') + ' · 存储 ' + esc(d.storage || '') + '</span>' +
      '</div>' +
      (versions.length
        ? '<div class="table-wrap"><table class="data">' +
          '<thead><tr><th>版本</th><th>超参 / 结构</th><th>评测指标</th><th>相对基准</th><th>显著性</th><th>数据指纹</th><th>操作</th></tr></thead>' +
          '<tbody>' + rows + '</tbody></table></div>'
        : evalPlaceholder('还没有登记的模型版本；点击「登记当前模型快照」会跑一次统计评测并保存指标与参数。')) +
      '<p class="card-note" style="margin:10px 0 0">登记会复用 10 分钟内的统计评测缓存；注册表只做本地治理与对比留档，不会自动改动线上模型参数。</p>';

    const addBtn = $('#regAdd');
    if (addBtn) addBtn.addEventListener('click', registerModelVersion);
    $$('#regBody [data-reg-champ]').forEach((b) => {
      b.addEventListener('click', () => registryAction('champion', b.dataset.regChamp));
    });
    $$('#regBody [data-reg-del]').forEach((b) => {
      b.addEventListener('click', () => registryAction('delete', b.dataset.regDel));
    });
  }

  async function registerModelVersion() {
    const btn = $('#regAdd');
    if (!btn || evalState.busy.register) return;
    let req;
    try {
      req = evalRequest({ maxTests: evalMaxTests(), label: ($('#regLabel') || {}).value || '' });
    } catch (e) { toast(e.message, true); return; }
    evalState.busy.register = true;
    btn.disabled = true;
    btn.textContent = '登记中…（复用评测缓存）';
    try {
      const r = await api('/api/model/registry', req, { timeout: 180000 });
      toast('已登记版本 ' + ((r.version && r.version.id) || ''));
      await loadRegistry();
    } catch (e) {
      toast('登记失败：' + e.message, true);
    } finally {
      evalState.busy.register = false;
      if ($('#regAdd')) { $('#regAdd').disabled = false; $('#regAdd').textContent = '登记当前模型快照'; }
    }
  }

  async function registryAction(kind, id) {
    if (!id) return;
    if (kind === 'delete' && !confirm('删除模型版本 ' + id + '？（若为 Champion 会自动提升最新的剩余版本）')) return;
    const url = kind === 'champion' ? '/api/model/registry/champion' : '/api/model/registry/delete';
    try {
      const r = await api(url, { id: id });
      if (kind === 'champion') toast('已设为 Champion：' + id);
      else toast('已删除版本：' + id + (r.championId ? ' · 当前 Champion ' + r.championId : ''));
      await loadRegistry();
    } catch (e) {
      toast('操作失败：' + e.message, true);
    }
  }

  // ---------------------------------------------------------------- 回测
  async function runBacktest() {
    if (state.params.dataFile === MANUAL_KEY && state.matches.length < 30) {
      toast('回测至少需要 30 场（现在 ' + state.matches.length + ' 场）', true);
      return;
    }
    const btn = $('#btRun');
    const body = $('#btBody');
    const start = $('#btStart').value.trim();
    const maxTests = parseInt($('#btMax').value, 10) || 50;
    btn.disabled = true;
    btn.textContent = '回测中…';
    body.innerHTML = '<div class="empty"><span class="big">◌</span><div>正在逐场重新训练模型，请稍候…</div></div>';
    try {
      const r = await api('/api/backtest', {
        dataFile: state.params.dataFile,
        matches: state.params.dataFile === MANUAL_KEY ? state.matches : undefined,
        halfLife: state.params.halfLife,
        ridge: state.params.ridge,
        maxTests: maxTests,
        start: start || null,
      }, { timeout: 180000 });
      renderBacktest(r);
      toast('回测完成：' + r.n + ' 场，耗时 ' + (r.elapsedMs / 1000).toFixed(1) + ' 秒');
    } catch (e) {
      body.innerHTML = '<div class="error-box">' + esc(e.message) + '</div>';
      toast(e.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = '开始回测';
    }
  }

  function renderBacktest(r) {
    const imp = r.improvement * 100;
    const metrics = '<div class="metric-grid">' +
      '<div class="metric ' + (r.acc1x2 >= 0.5 ? 'good' : 'warn') + '">' +
        '<div class="k">1X2 命中率</div><div class="v">' + pct(r.acc1x2) + '</div>' +
        '<div class="s">随机基线约 33%</div></div>' +
      '<div class="metric ' + (imp > 0 ? 'good' : 'bad') + '">' +
        '<div class="k">对数损失</div><div class="v">' + r.ll1x2.toFixed(4) + '</div>' +
        '<div class="s">基准 ' + r.llBase.toFixed(4) + ' · 改善 ' + signed(imp, 1) + '%</div></div>' +
      '<div class="metric ' + (r.accOU >= 0.5 ? 'good' : 'warn') + '">' +
        '<div class="k">进球方向命中率</div><div class="v">' + pct(r.accOU) + '</div>' +
        '<div class="s">总进球 ≥3 还是 ≤2 球</div></div>' +
      '<div class="metric"><div class="k">比分 Top1 命中</div><div class="v">' + pct(r.accScore1) +
        '</div><div class="s">永远猜 1-1 约 ' + pct(r.score11Base) + '</div></div>' +
      '<div class="metric"><div class="k">比分 Top3 命中</div><div class="v">' + pct(r.accScore3) +
        '</div><div class="s">真实比分落在模型前三</div></div>' +
      '<div class="metric"><div class="k">BTTS 命中</div><div class="v">' + pct(r.accBtts) +
        '</div><div class="s">双方是否都进球</div></div>' +
      '<div class="metric ' + (r.accHcap >= 0.5 ? 'good' : 'warn') + '">' +
        '<div class="k">让球方向命中</div><div class="v">' + pct(r.accHcap) +
        '</div><div class="s">按模型推荐整数线</div></div>' +
      '<div class="metric"><div class="k">Brier 分数</div><div class="v">' + r.brier1x2.toFixed(4) +
        '</div><div class="s">越小越好</div></div>' +
      '<div class="metric"><div class="k">测试场次</div><div class="v">' + r.n +
        '</div><div class="s">' + r.startDate + ' → ' + r.endDate + '</div></div>' +
      '<div class="metric"><div class="k">耗时</div><div class="v">' + (r.elapsedMs / 1000).toFixed(1) +
        's</div><div class="s">含逐场重训</div></div>' +
    '</div>';

    const calib = r.calibration.map((c) =>
      '<tr><td class="mono">' + c.label + '</td>' +
        '<td class="mono">' + c.n + '</td>' +
        '<td class="mono strong">' + (c.actual == null ? '—' : pct(c.actual)) + '</td>' +
        '<td class="mono">' + (c.predicted == null ? '—' : pct(c.predicted)) + '</td>' +
        '<td class="' + (c.actual == null ? 'dim' : Math.abs(c.actual - c.predicted) < 0.08 ? 'pos' : 'neg') + '">' +
          (c.actual == null ? '—' : Math.abs(c.actual - c.predicted) < 0.08 ? '吻合' : '偏差') + '</td>' +
      '</tr>').join('');

    const label = ['主胜', '平局', '客胜'];
    const expMk = (r.experts && r.experts.markets) || {};
    const expNames = Object.keys(expMk).filter((k) => expMk[k] === 'expert')
      .map((k) => EXP_LABELS[k] || k);
    const aiNames = Object.keys(expMk).filter((k) => expMk[k] === 'ai')
      .map((k) => EXP_LABELS[k] || k);
    const layerBits = [];
    if (expNames.length) layerBits.push('市场专家 ' + expNames.join('、'));
    if (aiNames.length) layerBits.push('AI 融合 ' + aiNames.join('、'));
    const expNote = (r.experts && r.experts.applied)
      ? '<p class="card-note" style="margin:-2px 0 12px">叠加层：' +
        (layerBits.length ? '已启用 ' + layerBits.join('；') : '全部市场保持矩阵输出') +
        '。注意：回测逐场只用该场之前的数据重训底层模型，但专家 / AI 叠加层使用当前已训练好的参数（覆盖其训练段），并非严格样本外；' +
        '场次在留出期内按时间均匀抽样，覆盖整个区间。</p>'
      : '';
    const rows = r.records.map((x) => {
      const hit = x.pick === x.actual;
      const pick = label[x.pick] + ' ' + pct(x.probs[x.pick]);
      return '<tr>' +
        '<td class="mono dim">' + x.date + '</td>' +
        '<td class="strong">' + esc(x.home) + ' vs ' + esc(x.away) + '</td>' +
        '<td class="mono strong" style="text-align:center">' + x.score + '</td>' +
        '<td class="mono ' + (x.hitScore1 ? 'hit' : 'dim') + '">' + (x.pickScore || '—') +
          (x.hitScore1 ? ' ✓' : '') + '</td>' +
        '<td class="mono">' + pick + '</td>' +
        '<td class="mono dim">' + pct(x.probs[0], 0) + ' / ' + pct(x.probs[1], 0) + ' / ' + pct(x.probs[2], 0) + '</td>' +
        '<td class="' + (hit ? 'hit' : 'miss') + '">' + (hit ? '✓ 命中' : '✗ 未中') + '</td>' +
      '</tr>';
    }).join('');

    $('#btBody').innerHTML = metrics + expNote +
      card('概率校准表', '预测主胜概率 vs 实际主胜率', '<div class="table-wrap"><table class="data">' +
        '<thead><tr><th>预测区间</th><th>场次</th><th>实际主胜率</th><th>平均预测</th><th>评价</th></tr></thead>' +
        '<tbody>' + calib + '</tbody></table></div>' +
        '<p class="card-note" style="margin:12px 0 0">两列越接近说明概率越可信；' +
        '仅几十场时波动很大，上百场后才有参考价值。</p>', 'span-12') +
      card('逐场明细', '最近在前', '<div class="table-wrap"><table class="data">' +
        '<thead><tr><th>日期</th><th>对阵</th><th style="text-align:center">比分</th>' +
        '<th style="text-align:center">比分首选</th><th>模型首选</th><th>概率分布</th><th>结果</th></tr></thead>' +
        '<tbody>' + rows + '</tbody></table></div>', 'span-12');
  }

  // ---------------------------------------------------------------- 上传
  async function uploadFile(file) {
    if (!file) return;
    if (!/\.(csv|json|txt)$/i.test(file.name)) {
      toast('只支持 CSV / JSON / TXT，Excel 请先「另存为 CSV」', true);
      return;
    }
    const buf = await file.arrayBuffer();
    let bin = '';
    const bytes = new Uint8Array(buf);
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    const b64 = btoa(bin);
    try {
      const res = await api('/api/upload', { name: file.name, data: b64 }, { timeout: 60000 });
      if (!res.added) {
        toast('已解析 ' + res.imported + ' 场，但都和数据库里的重复，没有新增');
        return;
      }
      const bits = ['已并入数据库：新增 ' + res.added + ' 场'];
      if (res.dup) bits.push('跳过重复 ' + res.dup + ' 场');
      if (res.normalized) bits.push('已自动拆分比分层');
      toast(bits.join('，'));
      const boot2 = await api('/api/bootstrap');
      state.datasets = boot2.datasets || [];
      state.params.dataFile = res.dataset ? res.dataset.file : state.params.dataFile;
      state.params.home = '';
      state.params.away = '';
      state.params.matchLeague = '';
      fillDatasetSelect();
      $('#datasetSelect').value = state.params.dataFile;
      await runAnalysis();
      if (state.tab === 'data') renderData(true);
    } catch (e) {
      toast('导入失败：' + e.message, true);
    }
  }

  // ---------------------------------------------------------------- 添加球队
  // 本队固定，每行一场：日期 + 主/客 + 对手 + 本队/对手进球 + 半场（可选）
  function taRowHtml() {
    return '<div class="ta-row">' +
      '<div class="ta-line">' +
        '<input class="ta-date" value="' + todayISO() + '" placeholder="YYYY-MM-DD" maxlength="10" title="比赛日期（留空用今天）">' +
        '<select class="ta-venue" title="本队是主是客"><option value="H">主场</option><option value="A">客场</option></select>' +
        '<button class="ta-del" type="button" title="删掉这场">×</button>' +
      '</div>' +
      '<div class="ta-line">' +
        '<input class="ta-opp" list="teamOptions" placeholder="对手" maxlength="24" spellcheck="false" autocomplete="off">' +
      '</div>' +
      '<div class="ta-line">' +
        '<span class="ta-lab">比分</span>' +
        '<input class="ta-gf" type="number" min="0" max="30" inputmode="numeric" placeholder="本队" title="本队进球">' +
        '<span class="ta-sep">:</span>' +
        '<input class="ta-ga" type="number" min="0" max="30" inputmode="numeric" placeholder="对手" title="对手进球">' +
        '<span class="ta-lab">半场</span>' +
        '<input class="ta-ht" placeholder="可空" maxlength="5" title="半场比分，可选；按本队视角，如 1-0">' +
      '</div>' +
    '</div>';
  }

  function renderTaRows(n) {
    const box = $('#teamAddRows');
    if (!box) return;
    box.innerHTML = '';
    for (let i = 0; i < Math.max(1, n || 1); i++) box.insertAdjacentHTML('beforeend', taRowHtml());
    updateTaHint();
  }

  function addTaRow() {
    const box = $('#teamAddRows');
    if (!box) return null;
    box.insertAdjacentHTML('beforeend', taRowHtml());
    updateTaHint();
    return box.lastElementChild;
  }

  function updateTaHint() {
    const el = $('#teamAddHint');
    if (!el) return;
    const name = ($('#teamAddName').value || '').trim();
    const known = name && (state.teams || []).some((t) => t.toLowerCase() === name.toLowerCase());
    el.textContent = name ? (known ? '已有球队 · 追加比赛' : '新球队 · 自动建模') : '写入数据库';
  }

  async function saveTeamAdd() {
    const nameEl = $('#teamAddName');
    const team = (nameEl.value || '').trim();
    if (!team) { toast('先填球队名', true); nameEl.focus(); return; }
    const rows = [];
    const badRows = [];
    $$('#teamAddRows .ta-row').forEach((row, i) => {
      const opp = row.querySelector('.ta-opp').value.trim();
      const gfRaw = row.querySelector('.ta-gf').value.trim();
      const gaRaw = row.querySelector('.ta-ga').value.trim();
      const htRaw = row.querySelector('.ta-ht').value.trim();
      if (!opp && !gfRaw && !gaRaw && !htRaw) return;         // 整行空：忽略
      const gf = parseInt(gfRaw, 10);
      const ga = parseInt(gaRaw, 10);
      const day = normDate(row.querySelector('.ta-date').value) || todayISO();
      const venue = row.querySelector('.ta-venue').value === 'A' ? 'A' : 'H';
      if (!opp || opp === team || !(gf >= 0 && gf <= 30) || !(ga >= 0 && ga <= 30)) {
        badRows.push(i + 1);
        return;
      }
      let ht = null;
      if (htRaw) {
        const mm = htRaw.match(/^(\d{1,2})\s*[-:：]\s*(\d{1,2})$/);
        const h = mm ? parseInt(mm[1], 10) : -1;
        const a = mm ? parseInt(mm[2], 10) : -1;
        if (!mm || h > gf || a > ga) { badRows.push(i + 1); return; }
        ht = h + '-' + a;
      }
      rows.push({ date: day, venue: venue, opp: opp, gf: gf, ga: ga, ht: ht });
    });
    if (!rows.length) { toast('每场至少要填对手和两队进球', true); return; }
    if (badRows.length) {
      toast('第 ' + badRows.join('、') + ' 行不完整（对手 / 比分 / 半场不对），先改一下', true);
      return;
    }
    const btn = $('#teamAddSave');
    btn.disabled = true;
    try {
      const r = await api('/api/team/add', { team: team, matches: rows });
      const bits = ['已写入数据库：' + team + ' 新增 ' + r.added + ' 场'];
      if (r.dup) bits.push('跳过重复 ' + r.dup + ' 场');
      if (r.teamNew) bits.push('新球队已自动建模');
      toast(bits.join('，'));
      nameEl.value = '';
      renderTaRows(1);
      state.params.dataFile = r.dataset ? r.dataset.file : state.params.dataFile;
      const boot2 = await api('/api/bootstrap');
      state.datasets = boot2.datasets || [];
      fillDatasetSelect();
      $('#datasetSelect').value = state.params.dataFile;
      await runAnalysis();
      if (state.tab === 'data') renderData(true);
    } catch (e) {
      toast('保存失败：' + e.message, true);
    } finally {
      btn.disabled = false;
    }
  }

  // ---------------------------------------------------------------- AI 助手（大模型 + Agent）
  // 后端：agent_graph.py（意图规划 + LangGraph 工作流 + AutoGen 审校 + 质量自检 + RAG 检索）
  // → llm_agent.py（OpenAI 兼容客户端 + 多步工具循环，同一步多工具并行）
  // + agent_tools.py（15 个本地工具）+ knowledge_base.py（本地知识库，BM25F 检索）
  // + prompt_templates.py（提示词模板工程）+ langchain_bridge.py（LCEL / BaseRetriever）
  // + multimodal.py（图片校验/压缩/视觉转述）+ ai_glossary.py（AI 术语库）。
  // 前端：流式读取 NDJSON 事件（workflow_start / plan / vision_start / vision_end / rag_start / rag_end /
  // llm_start / tool_start / tool_end / review_start / review_end / quality / final / error），实时展示编排阶段、计划、图片转述、知识库命中与工具轨迹。
  const AI_TOOL_LABELS = {
    analyze_match: '比赛建模分析',
    get_team: '球队档案',
    compare_teams: '球队对比',
    get_match_intel: '赛前情报',
    search_teams: '搜索球队',
    list_fixtures: '对阵表',
    get_standings: '联赛积分榜',
    get_player_stats: '球员榜',
    get_leagues: '联赛配置',
    get_data_overview: '数据概览',
    get_model_performance: '模型回测评估',
    get_model_benchmark: '模型统计评测',
    get_model_drift: '模型漂移监控',
    search_knowledge_base: '知识库检索',
    explain_ai_term: 'AI 术语解释',
  };
  const AI_ENGINE_LABELS = {
    auto: '自动',
    langgraph: 'LangGraph',
    autogen: 'LangGraph + AutoGen',
    builtin: '经典循环',
  };

  function aiEngineLabel(id) {
    return AI_ENGINE_LABELS[id] || id || '自动';
  }

  function aiEngineDesc(id) {
    if (id === 'autogen') return 'AutoGen 审校';
    if (id === 'langgraph') return 'LangGraph';
    if (id === 'builtin') return '经典循环';
    return '自动编排';
  }

  function aiToolLabel(name) {
    return AI_TOOL_LABELS[name] || name || '工具';
  }

  // ---- 多模态：图片上传（本地校验 + 浏览器端缩放压缩，最多 4 张，单张 ≤ 4MB） ----
  const AI_IMG_MAX = 4;
  const AI_IMG_MAX_BYTES = 4 * 1024 * 1024;
  const AI_IMG_MAX_SIDE = 1280;

  function readFileAsDataUrl(file) {
    return new Promise((resolve, reject) => {
      const fr = new FileReader();
      fr.onload = () => resolve(String(fr.result || ''));
      fr.onerror = () => reject(new Error('读取图片失败'));
      fr.readAsDataURL(file);
    });
  }

  function downscaleImage(dataUrl, mime, maxSide) {
    return new Promise((resolve) => {
      if (mime === 'image/gif') { resolve(dataUrl); return; }
      const img = new Image();
      img.onload = () => {
        let w = img.naturalWidth || img.width;
        let h = img.naturalHeight || img.height;
        if (!w || !h) { resolve(dataUrl); return; }
        const scale = Math.min(1, maxSide / Math.max(w, h));
        // 小图且体积不大时不重编码，避免无谓损失
        if (scale === 1 && dataUrl.length <= 2 * 1024 * 1024) { resolve(dataUrl); return; }
        w = Math.max(1, Math.round(w * scale));
        h = Math.max(1, Math.round(h * scale));
        try {
          const cv = document.createElement('canvas');
          cv.width = w; cv.height = h;
          const ctx = cv.getContext('2d');
          ctx.fillStyle = '#ffffff';
          ctx.fillRect(0, 0, w, h);
          ctx.drawImage(img, 0, 0, w, h);
          resolve(cv.toDataURL('image/jpeg', 0.82));
        } catch (err) { resolve(dataUrl); }
      };
      img.onerror = () => resolve(dataUrl);
      img.src = dataUrl;
    });
  }

  async function addAiImages(files) {
    const list = Array.from(files || []);
    if (!list.length) return;
    const allowed = ['image/png', 'image/jpeg', 'image/webp', 'image/gif'];
    let added = 0;
    for (const f of list) {
      if (state.ai.images.length >= AI_IMG_MAX) {
        toast('一次最多上传 ' + AI_IMG_MAX + ' 张图片', true);
        break;
      }
      const mime = String(f.type || '').toLowerCase();
      if (allowed.indexOf(mime) < 0) {
        toast('不支持的文件：' + (f.name || '') + '（仅支持 PNG / JPEG / WEBP / GIF）', true);
        continue;
      }
      if (f.size > AI_IMG_MAX_BYTES) {
        toast('图片过大（上限 4MB）：' + (f.name || ''), true);
        continue;
      }
      try {
        const raw = await readFileAsDataUrl(f);
        const dataUrl = await downscaleImage(raw, mime, AI_IMG_MAX_SIDE);
        const estBytes = Math.floor(dataUrl.length * 0.75);
        if (estBytes > AI_IMG_MAX_BYTES) {
          toast('压缩后仍超过 4MB：' + (f.name || ''), true);
          continue;
        }
        state.ai.images.push({
          id: 'img' + Date.now() + '_' + Math.random().toString(36).slice(2, 7),
          name: f.name || '图片', bytes: estBytes, dataUrl,
        });
        added += 1;
      } catch (e) {
        toast('读取图片失败：' + ((e && e.message) || ''), true);
      }
    }
    if (added) paintAiImages();
  }

  function removeAiImage(idx) {
    const i = Number(idx);
    if (!isFinite(i) || i < 0 || i >= state.ai.images.length) return;
    state.ai.images.splice(i, 1);
    paintAiImages();
  }

  function paintAiImages() {
    const box = $('#aiImgChips');
    if (!box) return;
    const rows = state.ai.images || [];
    box.innerHTML = rows.map((x, i) =>
      '<span class="ai-img-chip">' +
        '<img src="' + esc(x.dataUrl) + '" alt="">' +
        '<span class="ai-img-name" title="' + esc(x.name) + '">' + esc(x.name) + '</span>' +
        '<span class="ai-img-size">' + Math.max(1, Math.round((x.bytes || 0) / 1024)) + 'KB</span>' +
        '<button type="button" class="ai-img-x" data-act="ai-img-remove" data-i="' + i + '" title="移除">×</button>' +
      '</span>').join('');
    const bar = $('#aiAttachBar');
    if (bar) bar.classList.toggle('has-imgs', rows.length > 0);
  }

  function loadAiHistory() {
    try {
      const raw = localStorage.getItem(AI_LS_KEY);
      const arr = raw ? JSON.parse(raw) : [];
      if (!Array.isArray(arr)) return [];
      return arr.filter((m) => m && (m.role === 'user' || m.role === 'assistant') &&
        (m.content || m.error))
        .slice(-30)
        .map((m) => ({
          role: m.role,
          content: String(m.content || ''),
          error: m.error ? String(m.error) : '',
          trace: Array.isArray(m.trace) ? m.trace : [],
          steps: m.steps,
          usage: m.usage || null,
          model: m.model || '',
          truncated: !!m.truncated,
          plan: m.plan || null,
          quality: m.quality || null,
        }));
    } catch (e) { return []; }
  }

  function saveAiHistory() {
    try {
      const arr = state.ai.messages.slice(-30).map((m) => ({
        role: m.role, content: m.content || '', error: m.error || '',
        trace: Array.isArray(m.trace) ? m.trace : [],
        steps: m.steps, usage: m.usage || null, model: m.model || '',
        truncated: !!m.truncated,
        plan: m.plan || null,
        quality: m.quality || null,
      }));
      localStorage.setItem(AI_LS_KEY, JSON.stringify(arr));
    } catch (e) { /* 忽略 */ }
  }

  function aiShellHtml() {
    return '<div class="grid">' +
      '<section class="card span-12 ai-card">' +
        '<div class="card-head ai-head">' +
          '<div class="card-title"><i></i>AI 足球分析助手 <span class="pill" id="aiModelPill">读取配置中…</span></div>' +
          '<div class="ai-head-act">' +
            '<button class="rf-btn ghost" type="button" data-act="ai-config-toggle" id="aiCfgBtn">模型配置</button>' +
            '<button class="rf-btn ghost" type="button" data-act="ai-clear">清空对话</button>' +
          '</div>' +
        '</div>' +
        '<div class="ai-cfg" id="aiCfg" hidden>' + aiConfigFormHtml() + '</div>' +
        '<div class="ai-chat">' +
          '<div class="ai-msgs" id="aiMsgs"></div>' +
          '<div class="ai-quick" id="aiQuick"></div>' +
          '<div class="ai-attach" id="aiAttachBar">' +
            '<input type="file" id="aiImgInput" accept="image/png,image/jpeg,image/webp,image/gif" multiple hidden>' +
            '<button class="ai-attach-btn" type="button" data-act="ai-pick-image" title="上传比赛截图 / 图片，由视觉模型转述后交给 Agent">＋ 图片</button>' +
            '<span class="ai-attach-hint">多模态：最多 4 张图片（PNG / JPEG / WEBP / GIF，单张 ≤ 4MB），视觉模型转述后交给 Agent 分析</span>' +
            '<div class="ai-img-chips" id="aiImgChips"></div>' +
          '</div>' +
          '<div class="ai-input-row">' +
            '<textarea id="aiInput" class="ai-input" rows="1" spellcheck="false" ' +
              'placeholder="问点什么，例如：曼城 vs 阿森纳这场怎么看？ / 解释一下 LangChain LCEL / 也可以点「＋ 图片」上传截图"></textarea>' +
            '<button class="ai-send" id="aiSend" type="button" data-act="ai-send">发送</button>' +
          '</div>' +
          '<div class="ai-foot" id="aiFoot"></div>' +
        '</div>' +
      '</section>' +
    '</div>';
  }

  function aiConfigFormHtml() {
    return '<div class="ai-cfg-grid">' +
      '<label class="ai-field"><span>服务预设</span>' +
        '<select class="select" id="aiPreset"></select></label>' +
      '<label class="ai-field"><span>模型名称</span>' +
        '<input class="text-input" id="aiModel" spellcheck="false" autocomplete="off" placeholder="例如 deepseek-chat"></label>' +
      '<label class="ai-field ai-field-wide"><span>API 地址（OpenAI 兼容）</span>' +
        '<input class="text-input" id="aiBaseUrl" spellcheck="false" autocomplete="off" placeholder="https://api.deepseek.com/v1"></label>' +
      '<label class="ai-field ai-field-wide"><span>API Key（只保存在本机，接口不返回明文）</span>' +
        '<input class="text-input" id="aiApiKey" type="password" spellcheck="false" autocomplete="new-password" placeholder="粘贴你的 API Key"></label>' +
      '<label class="ai-field"><span>温度 temperature</span>' +
        '<input class="text-input" id="aiTemp" type="number" min="0" max="2" step="0.1" value="0.4"></label>' +
      '<label class="ai-field"><span>最大输出 tokens</span>' +
        '<input class="text-input" id="aiMaxTokens" type="number" min="64" max="8192" step="64" value="1800"></label>' +
      '<label class="ai-field"><span>最多工具步数</span>' +
        '<input class="text-input" id="aiSteps" type="number" min="1" max="12" step="1" value="6"></label>' +
      '<label class="ai-field"><span>编排引擎（LangGraph / AutoGen）</span>' +
        '<select class="select" id="aiEngine"></select></label>' +
      '<label class="ai-field"><span>知识库检索增强（RAG）</span>' +
        '<select class="select" id="aiRag"><option value="1">启用（推荐）</option><option value="0">关闭</option></select></label>' +
      '<label class="ai-field"><span>视觉模型（多模态，留空复用主模型）</span>' +
        '<input class="text-input" id="aiVisionModel" spellcheck="false" autocomplete="off" placeholder="留空则复用上面的模型（需支持图片输入）"></label>' +
      '<label class="ai-field"><span>多模态图片理解</span>' +
        '<select class="select" id="aiVisionEnabled"><option value="1">启用（推荐）</option><option value="0">关闭</option></select></label>' +
      '<label class="ai-field ai-field-wide"><span>自定义系统提示词（可选，留空使用内置足球分析助手规则）</span>' +
        '<textarea class="text-input ai-prompt" id="aiPrompt" rows="3" spellcheck="false" placeholder="留空即使用默认提示词"></textarea></label>' +
    '</div>' +
    '<div class="ai-cfg-act">' +
      '<button class="rf-btn" type="button" data-act="ai-save-config">保存配置</button>' +
      '<button class="rf-btn ghost" type="button" data-act="ai-test">测试连接</button>' +
      '<button class="rf-btn ghost" type="button" data-act="ai-clear-key">清除已存 Key</button>' +
      '<span class="ai-cfg-status" id="aiCfgStatus"></span>' +
    '</div>' +
    '<p class="ai-cfg-note">支持 DeepSeek / 通义千问（DashScope 兼容模式）/ OpenAI / Kimi / 本地 Ollama（本机地址可免 Key）及任何 OpenAI 兼容的 /chat/completions 接口；' +
      '编排引擎包含意图规划、LangGraph 工作流、并行工具调用（15 个本地工具，含 AI 术语解释）、AutoGen 审校与质量自检（可选依赖见 <code>requirements.txt</code>，未安装时自动回退经典循环）；' +
      'RAG 检索本地「知识库」（LangChain BaseRetriever / Runnable + BM25F），提示词由集中模板工程 <code>prompt_templates.py</code> 管理（{变量} 渲染预览）；' +
      '多模态支持上传比赛截图 / 图片由视觉模型（或主模型）转述后注入对话；AI 术语库内置 57 个术语，可对话提问「解释一下 RAG」或到「AI 能力栈」Tab 浏览；' +
      'Key 仅写入本机 <code>数据/大模型配置.json</code>。环境变量 <code>FOOTDAD_LLM_BASE_URL</code> / <code>FOOTDAD_LLM_API_KEY</code> / <code>FOOTDAD_LLM_MODEL</code> 优先级更高。</p>';
  }

  function renderAi() {
    const host = $('#view-ai');
    if (!host) return;
    if (!$('#aiShell', host)) {
      host.innerHTML = aiShellHtml();
      const card = $('#view-ai .ai-card');
      if (card) card.id = 'aiShell';
    }
    paintAiQuick();
    paintAiMessages(true);
    paintAiImages();
    if (state.ai.config) {
      paintAiConfig();
      paintAiFoot();
    } else {
      loadAiConfig();
    }
    const inp = $('#aiInput');
    if (inp && !state.ai.busy) autoGrowAiInput();
  }

  let aiConfigReq = null;
  async function loadAiConfig() {
    if (aiConfigReq) return aiConfigReq;
    aiConfigReq = (async () => {
      try {
        state.ai.config = await api('/api/ai/config');
      } catch (e) {
        toast('读取大模型配置失败：' + e.message, true);
      } finally {
        aiConfigReq = null;
      }
      paintAiConfig();
      paintAiFoot();
      if ($('#aiMsgs')) paintAiMessages(false);
      return state.ai.config;
    })();
    return aiConfigReq;
  }

  async function ensureAiConfig() {
    if (!state.ai.config) await loadAiConfig();
    return state.ai.config;
  }

  function updateAiKeyPlaceholder(cfg) {
    const el = $('#aiApiKey');
    if (!el || !cfg) return;
    if (cfg.key_from_env) el.placeholder = '已由环境变量 FOOTDAD_LLM_API_KEY 提供（留空不改动）';
    else if (cfg.has_key) el.placeholder = '已保存：' + (cfg.key_hint || '••••••••') + '（留空保持不变）';
    else if (cfg.local_ok) el.placeholder = '本地地址可留空不填';
    else el.placeholder = '粘贴你的 API Key';
  }

  function fillAiConfigForm(cfg) {
    if (!cfg || !$('#aiPreset')) return;
    const sel = $('#aiPreset');
    sel.innerHTML = (cfg.presets || []).map((p) =>
      '<option value="' + esc(p.id) + '">' + esc(p.label) + '</option>').join('');
    sel.value = cfg.preset || 'custom';
    $('#aiModel').value = cfg.model || '';
    $('#aiBaseUrl').value = cfg.base_url || '';
    $('#aiApiKey').value = '';
    updateAiKeyPlaceholder(cfg);
    $('#aiTemp').value = cfg.temperature != null ? cfg.temperature : 0.4;
    $('#aiMaxTokens').value = cfg.max_tokens != null ? cfg.max_tokens : 1800;
    $('#aiSteps').value = cfg.max_steps != null ? cfg.max_steps : 6;
    const engSel = $('#aiEngine');
    if (engSel) {
      const opts = (cfg.engine_options && cfg.engine_options.length)
        ? cfg.engine_options : [{ id: 'auto', label: '自动' }];
      engSel.innerHTML = opts.map((p) =>
        '<option value="' + esc(p.id) + '">' + esc(p.label) + '</option>').join('');
      engSel.value = cfg.engine || 'auto';
      const stack = cfg.stack || {};
      Array.from(engSel.options).forEach((opt) => {
        if (opt.value === 'langgraph' && !(stack.langgraph && stack.langgraph.ready)) opt.textContent += '（未安装）';
        if (opt.value === 'autogen' && !(stack.autogen && stack.autogen.ready)) opt.textContent += '（未安装）';
      });
    }
    const ragSel = $('#aiRag');
    if (ragSel) ragSel.value = cfg.rag_enabled === false ? '0' : '1';
    const vmEl = $('#aiVisionModel');
    if (vmEl) vmEl.value = cfg.vision_model || '';
    const veEl = $('#aiVisionEnabled');
    if (veEl) veEl.value = cfg.vision_enabled === false ? '0' : '1';
    $('#aiPrompt').value = cfg.system_prompt || '';
    const panel = $('#aiCfg');
    if (panel) panel.hidden = !state.ai.configOpen;
    state.ai.formLoaded = true;
  }

  function paintAiConfig() {
    const cfg = state.ai.config;
    const pill = $('#aiModelPill');
    if (pill) {
      if (!cfg) {
        pill.className = 'pill';
        pill.textContent = '读取配置中…';
        pill.title = '';
      } else if (cfg.configured) {
        pill.className = 'pill green';
        pill.textContent = '● ' + (cfg.model || '已配置');
        pill.title = 'API 地址：' + (cfg.base_url || '') +
          ((cfg.key_from_env || cfg.base_url_from_env || cfg.model_from_env) ? '（部分配置来自环境变量）' : '');
      } else {
        pill.className = 'pill gold';
        pill.textContent = '未配置 · 点「模型配置」';
        pill.title = '';
      }
    }
    if (cfg && !state.ai.formLoaded && $('#aiPreset')) fillAiConfigForm(cfg);
    const panel = $('#aiCfg');
    if (panel) panel.hidden = !state.ai.configOpen;
    const btn = $('#aiCfgBtn');
    if (btn) btn.textContent = state.ai.configOpen ? '收起配置' : '模型配置';
    if (cfg) updateAiKeyPlaceholder(cfg);
  }

  function openAiConfig(open) {
    state.ai.configOpen = open !== false;
    const panel = $('#aiCfg');
    if (panel) panel.hidden = !state.ai.configOpen;
    const btn = $('#aiCfgBtn');
    if (btn) btn.textContent = state.ai.configOpen ? '收起配置' : '模型配置';
    if (state.ai.configOpen) {
      const el = state.ai.config && state.ai.config.has_key ? $('#aiModel') : $('#aiApiKey');
      if (el) el.focus();
    }
  }

  function applyAiPreset(id) {
    const list = (state.ai.config && state.ai.config.presets) || [];
    const p = list.find((x) => x.id === id);
    if (!p || p.id === 'custom') return;
    if ($('#aiBaseUrl')) $('#aiBaseUrl').value = p.base_url || '';
    if ($('#aiModel')) $('#aiModel').value = p.model || '';
  }

  function aiConfigFormBody(extra) {
    const val = (id) => { const el = $('#' + id); return el ? el.value : ''; };
    const body = {
      preset: val('aiPreset') || 'custom',
      base_url: String(val('aiBaseUrl')).trim(),
      model: String(val('aiModel')).trim(),
      temperature: parseFloat(val('aiTemp') || '0.4'),
      max_tokens: parseInt(val('aiMaxTokens') || '1800', 10),
      max_steps: parseInt(val('aiSteps') || '6', 10),
      engine: val('aiEngine') || 'auto',
      rag_enabled: val('aiRag') !== '0',
      vision_model: String(val('aiVisionModel')).trim(),
      vision_enabled: val('aiVisionEnabled') !== '0',
      system_prompt: String(val('aiPrompt')).trim(),
    };
    if (!isFinite(body.temperature)) body.temperature = 0.4;
    if (!isFinite(body.max_tokens)) body.max_tokens = 1800;
    if (!isFinite(body.max_steps)) body.max_steps = 6;
    const key = String(val('aiApiKey')).trim();
    if (key) body.api_key = key;
    return Object.assign(body, extra || {});
  }

  async function saveAiConfigForm() {
    const btn = $('[data-act="ai-save-config"]');
    const status = $('#aiCfgStatus');
    if (btn) btn.disabled = true;
    if (status) { status.className = 'ai-cfg-status'; status.textContent = '保存中…'; }
    try {
      const r = await api('/api/ai/config', aiConfigFormBody());
      state.ai.config = r;
      state.ai.formLoaded = false;
      fillAiConfigForm(r);
      paintAiConfig();
      paintAiFoot();
      paintAiMessages(false);
      if (status) { status.className = 'ai-cfg-status ok'; status.textContent = '配置已保存到本机'; }
      toast('大模型配置已保存');
    } catch (e) {
      if (status) { status.className = 'ai-cfg-status err'; status.textContent = '保存失败：' + e.message; }
      toast('保存失败：' + e.message, true);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function testAiConfigForm() {
    const btn = $('[data-act="ai-test"]');
    const status = $('#aiCfgStatus');
    if (btn) { btn.disabled = true; btn.textContent = '测试中…'; }
    if (status) { status.className = 'ai-cfg-status'; status.textContent = '正在请求模型接口（最多约 30 秒）…'; }
    try {
      const r = await api('/api/ai/test', aiConfigFormBody(), { timeout: 45000 });
      if (status) {
        status.className = 'ai-cfg-status ok';
        status.textContent = '连接成功 · ' + (r.model || '') +
          (r.latencyMs != null ? ' · ' + r.latencyMs + ' ms' : '') +
          ' · 回复「' + (r.reply || '') + '」';
      }
      toast('模型连接成功');
    } catch (e) {
      if (status) { status.className = 'ai-cfg-status err'; status.textContent = '连接失败：' + e.message; }
      toast('连接失败：' + e.message, true);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '测试连接'; }
    }
  }

  async function clearAiKey() {
    if (!confirm('确定清除本机保存的大模型 API Key？')) return;
    try {
      const r = await api('/api/ai/config', { clear_key: true });
      state.ai.config = r;
      state.ai.formLoaded = false;
      fillAiConfigForm(r);
      paintAiConfig();
      paintAiFoot();
      paintAiMessages(false);
      toast('已清除保存的 API Key');
    } catch (e) { toast('清除失败：' + e.message, true); }
  }

  function aiWelcomeHtml() {
    const cfg = state.ai.config;
    const f = state.result && state.result.fixture;
    const hasPair = f && f.home && f.away;
    return '<div class="ai-welcome">' +
      '<div class="ai-welcome-title">AI 足球分析助手</div>' +
      '<div class="ai-welcome-text">我会先规划分析路径 → 检索本地知识库（RAG，LangChain Runnable）→ 调用 15 个本地工具（比赛建模、球队档案、积分榜、球员榜、赛前情报、模型回测与统计评测、漂移监控、AI 术语解释等）拿真实数据；支持上传比赛截图 / 图片，由视觉模型转述后注入对话（多模态）；必要时由 AutoGen 审校并做质量自检，再给出带依据与来源标注的中文解读。' +
        (cfg && !cfg.configured
          ? '<br><b class="ai-gold">当前还没配置大模型</b>：点右上角「模型配置」填写 API 地址 / 模型 / API Key 并保存，或填入本机 Ollama 地址。'
          : '') +
      '</div>' +
      '<div class="ai-welcome-tips">' +
        (hasPair ? '<span class="pill">当前对阵：<b>' + esc(f.home) + ' vs ' + esc(f.away) + '</b></span>' : '') +
        '<span class="pill">15 个本地工具</span><span class="pill">意图规划</span><span class="pill">LangGraph 编排</span>' +
        '<span class="pill">AutoGen 审校</span><span class="pill">RAG 知识库</span><span class="pill">LangChain LCEL</span>' +
        '<span class="pill">提示词模板</span><span class="pill">多模态图片</span><span class="pill">AI 术语库</span><span class="pill">质量自检</span>' +
      '</div>' +
    '</div>';
  }

  function aiTraceHtml(trace, idx, open, live) {
    const rows = trace.map((t) => {
      const cls = t.running ? 'run' : (t.ok ? 'ok' : 'err');
      const stateTxt = t.running ? '运行中…' : (t.ok ? (t.ms != null ? t.ms + ' ms' : '完成') : '失败');
      const args = String(t.arguments || '').trim();
      const hasArgs = args && args !== '{}';
      return '<div class="ai-trace-row ' + cls + '">' +
        '<div class="ai-trace-row-head">' +
          (t.running ? '<span class="spinner ai-spin-sm"></span>' : '<span class="ai-tdot"></span>') +
          '<b>' + esc(aiToolLabel(t.name)) + '</b>' +
          '<code>' + esc(t.name || '') + '</code>' +
          '<span class="ai-trace-state">' + esc(stateTxt) + '</span>' +
        '</div>' +
        (hasArgs ? '<div class="ai-trace-args">参数：<code>' + esc(args) + '</code></div>' : '') +
        (t.error ? '<div class="ai-trace-err">' + esc(t.error) + '</div>' : '') +
        (t.preview ? '<details class="ai-trace-detail"><summary>查看工具返回</summary><pre>' +
          esc(String(t.preview)) + '</pre></details>' : '') +
      '</div>';
    }).join('');
    if (live) {
      return '<div class="ai-trace is-open is-live">' +
        '<div class="ai-trace-head-line"><span class="ai-arrow">▾</span>工具调用轨迹 · 进行中</div>' +
        '<div class="ai-trace-list">' + rows + '</div></div>';
    }
    return '<div class="ai-trace' + (open ? ' is-open' : '') + '">' +
      '<button class="ai-trace-toggle" type="button" data-act="ai-trace-toggle" data-i="' + idx + '">' +
        '<span class="ai-arrow">' + (open ? '▾' : '▸') + '</span>工具调用轨迹 · ' + trace.length + ' 项' +
      '</button>' +
      (open ? '<div class="ai-trace-list">' + rows + '</div>' : '') +
    '</div>';
  }

  function paintAiMessages(scroll) {
    const box = $('#aiMsgs');
    if (!box) return;
    const parts = [];
    if (!state.ai.messages.length && !state.ai.live) parts.push(aiWelcomeHtml());
    state.ai.messages.forEach((m, i) => {
      if (m.role === 'user') {
        const imgs = Array.isArray(m.images) && m.images.length
          ? '<div class="ai-msg-imgs">' + m.images.map((im) =>
              '<img src="' + esc(im && im.dataUrl ? im.dataUrl : '') + '" alt="">').join('') + '</div>'
          : '';
        parts.push('<div class="ai-msg user"><div class="ai-bubble">' +
          (m.content ? esc(m.content) : '') + imgs + '</div></div>');
        return;
      }
      const hasTrace = Array.isArray(m.trace) && m.trace.length;
      let body = m.error
        ? '<div class="ai-err">' + esc(m.error) + '</div>'
        : '<div class="ai-md">' + md(m.content || '') + '</div>';
      if (m.truncated) {
        body = '<div class="ai-warn">已达到最大工具步数上限，以下是强制收尾的总结</div>' + body;
      }
      const metaBits = [];
      if (m.engine) metaBits.push(aiEngineDesc(m.engine));
      if (m.plan && m.plan.label) metaBits.push('意图 ' + m.plan.label);
      if (m.steps) metaBits.push('工具步数 ' + m.steps);
      if (m.rag && m.rag.enabled) {
        const nh = (m.rag.hits || []).length;
        metaBits.push(nh ? 'RAG ' + nh + ' 条' : 'RAG 无命中');
      }
      if (m.multimodal && m.multimodal.count) {
        metaBits.push('多模态 ' + (m.multimodal.ok || 0) + '/' + m.multimodal.count + ' 张' +
          (m.multimodal.ms ? ' · ' + m.multimodal.ms + ' ms' : ''));
      }
      if (m.review && m.review.engine) {
        metaBits.push(m.review.ok ? (m.review.changed ? 'AutoGen 已修订' : 'AutoGen 审校通过')
          : 'AutoGen 未完成');
      }
      if (m.quality && m.quality.score != null) {
        const nIssues = Array.isArray(m.quality.issues) ? m.quality.issues.length : 0;
        metaBits.push('质量自检 ' + m.quality.score + (nIssues ? ' · ' + nIssues + ' 项提示' : ''));
      }
      if (m.model) metaBits.push(m.model);
      if (m.usage && (m.usage.prompt_tokens || m.usage.completion_tokens || m.usage.total_tokens)) {
        const tk = m.usage.total_tokens || ((m.usage.prompt_tokens || 0) + (m.usage.completion_tokens || 0));
        metaBits.push('tokens ' + tk);
      }
      const cites = [];
      if (m.rag && Array.isArray(m.rag.citations)) {
        m.rag.citations.forEach((c) => {
          const t = c && (c.title || c.doc);
          if (t && cites.indexOf(t) < 0) cites.push(t);
        });
      }
      const refsHtml = cites.length
        ? '<div class="ai-refs"><b>知识库参考：</b>' + cites.map((t) => '<span class="ai-ref-chip">' + esc(t) + '</span>').join('') + '</div>'
        : '';
      const qIssues = (m.quality && Array.isArray(m.quality.issues)) ? m.quality.issues : [];
      const qualityHtml = qIssues.length
        ? '<div class="ai-warn">质量自检 ' + esc(String(m.quality.score != null ? m.quality.score : '')) +
          ' 分：' + qIssues.map((x) => esc(String((x && x.message) || (x && x.code) || ''))).join('；') + '</div>'
        : '';
      parts.push('<div class="ai-msg assistant">' +
        '<div class="ai-role">AI 助手</div>' +
        '<div class="ai-bubble">' + body + qualityHtml + refsHtml +
          (metaBits.length ? '<div class="ai-meta">' + esc(metaBits.join(' · ')) + '</div>' : '') +
        '</div>' +
        (hasTrace ? aiTraceHtml(m.trace, i, !!state.ai.traceOpen[i], false) : '') +
      '</div>');
    });
    if (state.ai.live) {
      const lv = state.ai.live;
      const lvTags = [];
      if (lv.engine) lvTags.push(aiEngineDesc(lv.engine));
      if (lv.plan && lv.plan.label) lvTags.push('意图 ' + lv.plan.label);
      if (lv.vision && lv.vision.running) lvTags.push('多模态转述中 · ' + lv.vision.count + ' 张');
      else if (lv.vision && lv.vision.done) lvTags.push('多模态 ' + (lv.vision.ok || 0) + '/' + lv.vision.count + ' 张');
      if (lv.rag && lv.rag.done) {
        lvTags.push(lv.rag.hits && lv.rag.hits.length
          ? 'RAG 命中 ' + lv.rag.hits.length + ' 条'
          : (lv.rag.error ? 'RAG 异常' : 'RAG 无命中'));
      }
      if (lv.review && lv.review.done) {
        lvTags.push(lv.review.ok ? (lv.review.changed ? 'AutoGen 已修订' : 'AutoGen 审校通过')
          : 'AutoGen 未完成');
      }
      const lvLines = (lv.rag && lv.rag.done && lv.rag.hits && lv.rag.hits.length)
        ? '<div class="ai-live-rag">命中：' + lv.rag.hits.slice(0, 4).map((h) =>
          esc(h.title || '') + (h.heading && h.heading !== h.title ? ' / ' + esc(h.heading) : '')).join('；') + '</div>'
        : '';
      const lvPlan = (lv.plan && Array.isArray(lv.plan.steps) && lv.plan.steps.length)
        ? '<div class="ai-live-rag">计划：' + lv.plan.steps.slice(0, 4).map((s) => esc(String(s))).join(' → ') + '</div>'
        : '';
      const lvVision = (lv.vision && lv.vision.done && lv.vision.count)
        ? '<div class="ai-live-rag">图片：' + (lv.vision.failed
            ? '成功 ' + (lv.vision.ok || 0) + ' 张，失败 ' + lv.vision.failed + ' 张'
            : '已转述 ' + lv.vision.count + ' 张 · ' + esc(lv.vision.model || '')) + '</div>'
        : '';
      parts.push('<div class="ai-msg assistant is-live">' +
        '<div class="ai-role">AI 助手</div>' +
        '<div class="ai-bubble"><div class="ai-phase"><span class="spinner"></span>' +
          esc(lv.phase || '处理中…') + '</div>' +
          (lvTags.length ? '<div class="ai-live-tags">' + lvTags.map((t) => '<span class="pill">' + esc(t) + '</span>').join('') + '</div>' : '') +
          lvPlan + lvVision + lvLines + '</div>' +
        (lv.trace && lv.trace.length ? aiTraceHtml(lv.trace, -1, true, true) : '') +
      '</div>');
    }
    box.innerHTML = parts.join('');
    if (scroll !== false) box.scrollTop = box.scrollHeight;
  }

  function paintAiQuick() {
    const box = $('#aiQuick');
    if (!box) return;
    const f = state.result && state.result.fixture;
    const qs = [];
    if (f && f.home && f.away) {
      qs.push({
        label: 'AI 解读 ' + f.home + ' vs ' + f.away,
        q: '请解读当前对阵：' + f.home + ' vs ' + f.away +
          (state.params.neutral ? '（中立场）' : '') +
          '。请调用本地模型工具获取分析、球队档案与必要的赛前情报，给出胜平负倾向、最可能比分、总进球与双方进球判断、让球参考，并说明关键依据与风险点。',
      });
    }
    qs.push({ label: '系统数据概览', q: '帮我概览一下当前系统的数据：数据库里有多少场比赛、多少支球队、覆盖哪些联赛，以及对阵表、球员榜和模型训练的状态。' });
    qs.push({ label: '模型回测准不准', q: '请调用模型回测评估工具，告诉我模型在胜平负、大小球、双方进球上的命中率与对数损失，以及这个模型适合怎么参考。' });
    qs.push({ label: '模型统计上显著吗', q: '请调用模型统计评测工具，告诉我模型的 95% 置信区间、Diebold-Mariano 检验的 p 值是否显著、ECE 校准误差与月度稳定性，并评估模型漂移是否健康。' });
    qs.push({ label: '英超积分榜', q: '请列出英超联赛积分榜前 10 名，并简单点评前四的格局。' });
    qs.push({ label: '英超射手榜', q: '请列出英超进球榜前 10 名，并指出谁最有可能争夺金靴。' });
    qs.push({ label: '未来对阵', q: '对阵表里接下来有哪些比赛？请按日期列出来，并挑一场你最感兴趣的分析一下。' });
    const h = (f && f.home) || '曼城';
    const a = (f && f.away) || '阿森纳';
    qs.push({ label: h + ' 与 ' + a + ' 对比', q: '请对比一下' + h + '和' + a + '两队的实力、近期状态与历史交锋，并分析他们交手的胜负概率。' });
    qs.push({ label: '解释 AI 术语', q: '请解释一下 RAG、Agent、LangChain、提示词工程和多模态这些 AI 术语，并说明它们在本系统里是怎么实现的。' });
    qs.push({ label: '提示词模板有哪些', q: '本系统的提示词模板工程有哪些模板？请按分类介绍并说明各自用途。' });
    box.innerHTML = qs.map((x) =>
      '<button class="ai-quick-chip" type="button" data-act="ai-quick" data-q="' + esc(x.q) + '">' +
        esc(x.label) + '</button>').join('');
  }

  function paintAiFoot() {
    const el = $('#aiFoot');
    if (!el) return;
    const cfg = state.ai.config;
    const f = state.result && state.result.fixture;
    if (!cfg) { el.innerHTML = ''; return; }
    if (!cfg.configured) {
      el.innerHTML = '<span class="ai-foot-warn">未配置大模型：当前还不能发送消息。</span>' +
        '<button class="rf-btn" type="button" data-act="ai-config-open">去配置</button>';
      return;
    }
    const src = '数据源 ' + (state.params.dataFile || '—') +
      (f && f.home && f.away ? ' · 当前对阵 ' + f.home + ' vs ' + f.away : '');
    const envTxt = (cfg.key_from_env || cfg.base_url_from_env || cfg.model_from_env) ? ' · 部分配置来自环境变量' : '';
    const stack = cfg.stack || {};
    const lgReady = stack.langgraph && stack.langgraph.ready;
    const agReady = stack.autogen && stack.autogen.ready;
    const ragSt = stack.rag || {};
    const lcSt = stack.langchain || {};
    const ptSt = stack.prompts || {};
    const glSt = stack.glossary || {};
    const mmSt = stack.multimodal || {};
    const engTxt = '引擎 ' + aiEngineLabel(cfg.engine || 'auto') +
      (lgReady ? ' · LangGraph ' + (stack.langgraph.version || '') : ' · 无 LangGraph') +
      (agReady ? ' · AutoGen ' + (stack.autogen.version || '') : ' · 无 AutoGen');
    const ragTxt = cfg.rag_enabled === false ? ' · RAG 已关闭'
      : ' · RAG ' + (ragSt.docs ? ragSt.docs + ' 篇/' + ragSt.chunks + ' 块' : '未索引');
    const extraTxt = ' · LangChain ' + (lcSt.ready ? (lcSt.version || '就绪') : '未安装') +
      ' · 提示词模板 ' + (ptSt.templates || 0) +
      ' · 术语库 ' + (glSt.total || 0) +
      ' · 多模态 ' + (mmSt.ready ? '开' : '关') +
      ' · 工具 ' + (stack.tools || 15);
    el.innerHTML = '<span>模型 ' + esc(cfg.model || '') + ' · ' + esc(engTxt) + esc(ragTxt) + esc(extraTxt) +
      ' · 本地工具取数 · ' + esc(src) + esc(envTxt) +
      ' · Enter 发送 / Shift+Enter 换行</span>';
  }

  function setAiBusyUi(on) {
    const btn = $('#aiSend');
    if (!btn) return;
    btn.textContent = on ? '停止' : '发送';
    btn.classList.toggle('is-stop', !!on);
  }

  function autoGrowAiInput() {
    const el = $('#aiInput');
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = Math.min(el.scrollHeight, 160) + 'px';
  }

  function clearAiChat() {
    if (!state.ai.messages.length) { toast('对话已经是空的'); return; }
    if (!confirm('清空全部对话记录？（只清浏览器本地历史）')) return;
    state.ai.messages = [];
    state.ai.traceOpen = Object.create(null);
    state.ai.images = [];
    saveAiHistory();
    paintAiImages();
    paintAiMessages(false);
  }

  function submitAiInput() {
    const inp = $('#aiInput');
    if (!inp) return;
    if (state.ai.busy) {
      if (state.ai.abort) state.ai.abort.abort();
      return;
    }
    const v = inp.value.trim();
    if (!v && !(state.ai.images && state.ai.images.length)) return;
    const ready = !!(state.ai.config && state.ai.config.configured);
    if (ready) { inp.value = ''; autoGrowAiInput(); }
    sendAiMessage(v);
  }

  // 返回 true 表示流里已经给出结论（final 或 error）
  function handleAiEvent(ev) {
    if (!ev || !ev.type) return false;
    const live = state.ai.live;
    if (ev.type === 'workflow_start') {
      if (live) {
        live.engine = ev.engine || '';
        live.workflow = ev.workflow || null;
        if (ev.plan) live.plan = ev.plan;
        live.phase = '编排工作流 · ' + aiEngineLabel(ev.engine) +
          '（' + ((ev.nodes || []).join(' → ')) + '）';
      }
      paintAiMessages(true);
      return false;
    }
    if (ev.type === 'plan') {
      if (live) {
        live.plan = ev.plan || ev;
        if (live.plan && live.plan.label) {
          live.phase = '规划分析路径 · ' + live.plan.label;
        }
      }
      paintAiMessages(true);
      return false;
    }
    if (ev.type === 'quality') {
      if (live) live.quality = ev.quality || null;
      return false;
    }
    if (ev.type === 'rag_start') {
      if (live) {
        live.phase = ev.enabled === false ? '知识库检索已关闭' : '检索本地知识库（RAG）…';
        live.rag = { running: true, done: false, hits: [], citations: [], error: '' };
      }
      paintAiMessages(true);
      return false;
    }
    if (ev.type === 'rag_end') {
      if (live) {
        const hits = Array.isArray(ev.hits) ? ev.hits : [];
        live.rag = { done: true, enabled: ev.enabled !== false, hits,
          citations: Array.isArray(ev.citations) ? ev.citations : [],
          ms: ev.ms || 0, error: ev.error || '' };
        if (ev.enabled === false) live.phase = '知识库检索已关闭，开始调用模型…';
        else if (hits.length) live.phase = '知识库命中 ' + hits.length + ' 条（' + (ev.ms || 0) + ' ms）· 调用模型分析…';
        else live.phase = ev.error ? '知识库检索失败，继续调用模型…' : '知识库未命中，继续调用模型…';
      }
      paintAiMessages(true);
      return false;
    }
    if (ev.type === 'review_start') {
      if (live) {
        live.phase = 'AutoGen 审校智能体核对证据与回答…';
        live.review = { running: true, done: false };
      }
      paintAiMessages(true);
      return false;
    }
    if (ev.type === 'review_end') {
      if (live) {
        live.review = { done: true, ok: !!ev.ok, changed: !!ev.changed,
          ms: ev.ms || 0, error: ev.error || '' };
        live.phase = ev.ok
          ? (ev.changed ? '审校完成 · 已修订回答' : '审校完成 · 草稿通过')
          : '审校未完成 · 使用草稿回答';
      }
      paintAiMessages(true);
      return false;
    }
    if (ev.type === 'vision_start') {
      if (live) {
        live.phase = '多模态 · 视觉模型转述 ' + (ev.count || 0) + ' 张图片…';
        live.vision = { running: true, done: false, count: ev.count || 0,
          model: ev.model || '', items: [] };
      }
      paintAiMessages(true);
      return false;
    }
    if (ev.type === 'vision_end') {
      if (live) {
        live.vision = { done: true, count: ev.count || 0, ok: ev.ok || 0,
          failed: ev.failed || 0, model: ev.model || '', ms: ev.ms || 0,
          error: ev.error || '', items: Array.isArray(ev.items) ? ev.items : [] };
        live.phase = (ev.failed ? '图片转述完成（' + (ev.ok || 0) + '/' + (ev.count || 0) +
          ' 张成功）' : '图片转述完成（' + (ev.count || 0) + ' 张）') + ' · 开始分析…';
      }
      paintAiMessages(true);
      return false;
    }
    if (ev.type === 'llm_start') {
      if (live) {
        live.step = ev.step || 0;
        live.maxSteps = ev.maxSteps || 0;
        live.phase = ev.finalizing ? '整理最终回答…'
          : ('思考中 · 第 ' + (ev.step || 1) + ' / ' + (ev.maxSteps || 6) + ' 步');
      }
      paintAiMessages(true);
      return false;
    }
    if (ev.type === 'tool_start') {
      if (live) {
        live.phase = '调用工具 · ' + aiToolLabel(ev.name);
        live.trace.push({
          step: ev.step, id: ev.id, name: ev.name, arguments: ev.arguments || '',
          ok: null, ms: null, error: '', preview: '', running: true,
        });
      }
      paintAiMessages(true);
      return false;
    }
    if (ev.type === 'tool_end') {
      if (live) {
        let row = live.trace.find((t) => t.id === ev.id && t.running);
        if (!row) {
          row = { step: ev.step, id: ev.id, name: ev.name, arguments: '' };
          live.trace.push(row);
        }
        row.ok = !!ev.ok;
        row.ms = ev.ms;
        row.error = ev.error || '';
        row.preview = ev.preview || '';
        row.running = false;
        live.phase = '模型阅读工具结果…';
      }
      paintAiMessages(true);
      return false;
    }
    if (ev.type === 'final') {
      state.ai.messages.push({
        role: 'assistant',
        content: String(ev.content || ''),
        trace: Array.isArray(ev.trace) ? ev.trace : (live ? live.trace : []),
        steps: ev.steps,
        usage: ev.usage || null,
        model: ev.model || '',
        truncated: !!ev.truncated,
        engine: ev.engine || (live && live.engine) || '',
        workflow: ev.workflow || (live && live.workflow) || null,
        rag: ev.rag || (live && live.rag && live.rag.done ? live.rag : null),
        review: ev.review || (live && live.review && live.review.done ? live.review : null),
        plan: ev.plan || (live && live.plan) || null,
        quality: ev.quality || (live && live.quality) || null,
        multimodal: ev.multimodal || (live && live.vision && live.vision.done ? live.vision : null),
      });
      state.ai.live = null;
      paintAiMessages(true);
      return true;
    }
    if (ev.type === 'error') {
      const msg = String(ev.error || '模型调用失败');
      state.ai.messages.push({
        role: 'assistant', content: '', error: msg,
        trace: live ? live.trace : [],
      });
      state.ai.live = null;
      toast(msg, true);
      paintAiMessages(true);
      return true;
    }
    return false;
  }

  async function sendAiMessage(text) {
    const pendingImgs = (state.ai.images || []).slice();
    let q = String(text == null ? '' : text).trim();
    if (!q && pendingImgs.length) q = '请分析这些图片的内容，并结合当前对阵给出解读。';
    if (!q || state.ai.busy) return;
    const cfg = await ensureAiConfig();
    if (!cfg || !cfg.configured) {
      toast('先展开「模型配置」填写 API Key / 模型并保存', true);
      openAiConfig(true);
      return;
    }
    if (state.ai.busy) return;
    state.ai.messages.push({
      role: 'user', content: q,
      images: pendingImgs.map((x) => ({ dataUrl: x.dataUrl, name: x.name })),
    });
    state.ai.images = [];
    paintAiImages();
    if (state.ai.messages.length > 30) state.ai.messages = state.ai.messages.slice(-30);
    saveAiHistory();
    state.ai.busy = true;
    state.ai.live = { phase: '连接模型…', trace: [], step: 0, maxSteps: 0,
      engine: '', workflow: null, rag: null, review: null, plan: null, quality: null, vision: null };
    const ac = new AbortController();
    state.ai.abort = ac;
    // 流式响应空闲超时：90 秒内没有收到任何新内容就自动中止，避免界面永久卡在「处理中…」
    let idleTimedOut = false;
    let idleTimer = null;
    const touchIdle = () => {
      if (idleTimer) clearTimeout(idleTimer);
      idleTimer = setTimeout(() => {
        idleTimedOut = true;
        try { ac.abort(); } catch (err) { /* 忽略 */ }
      }, 90000);
    };
    touchIdle();
    setAiBusyUi(true);
    paintAiMessages(true);

    // 历史只发最近 12 条 user/assistant 文本（错误占位不算内容）
    const history = state.ai.messages
      .filter((m) => (m.role === 'user' || m.role === 'assistant') && String(m.content || '').trim())
      .slice(-12)
      .map((m) => ({ role: m.role, content: m.content }));
    const fx = (state.result && state.result.fixture) || {};
    const ctx = {
      home: fx.home || state.params.home || '',
      away: fx.away || state.params.away || '',
      dataFile: state.params.dataFile || '',
      tab: state.tab || 'ai',
    };
    let concluded = false;
    const chatBody = { messages: history, context: ctx };
    if (pendingImgs.length) chatBody.images = pendingImgs.map((x) => x.dataUrl);
    try {
      const res = await fetch('/api/ai/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(chatBody),
        signal: ac.signal,
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(data.error || ('请求失败 (' + res.status + ')'));
      }
      if (!res.body || !res.body.getReader) {
        throw new Error('当前浏览器不支持流式读取，请换用新版 Chrome / Edge');
      }
      const reader = res.body.getReader();
      const dec = new TextDecoder('utf-8');
      let buf = '';
      const pump = (line) => {
        const s = line.trim();
        if (!s) return;
        let ev;
        try { ev = JSON.parse(s); } catch (err) { return; }
        if (handleAiEvent(ev)) concluded = true;
      };
      while (true) {
        const r = await reader.read();
        touchIdle();
        if (r.done) break;
        buf += dec.decode(r.value, { stream: true });
        let idx;
        while ((idx = buf.indexOf('\n')) >= 0) {
          pump(buf.slice(0, idx));
          buf = buf.slice(idx + 1);
        }
      }
      buf += dec.decode();
      if (buf.trim()) pump(buf);
      if (!concluded) throw new Error('模型连接提前断开，没有收到最终回答，请重试');
    } catch (e) {
      if (concluded) {
        /* 已收到结论，忽略收尾阶段的网络中断 */
      } else if (e && e.name === 'AbortError') {
        const stopMsg = idleTimedOut
          ? 'AI 响应超时（90 秒没有收到新内容），已自动中止，请重试'
          : '已停止生成';
        state.ai.messages.push({
          role: 'assistant', content: '', error: stopMsg,
          trace: state.ai.live ? state.ai.live.trace : [],
        });
        toast(stopMsg, !!idleTimedOut);
      } else {
        const msg = (e && e.message) || String(e) || '请求失败';
        state.ai.messages.push({
          role: 'assistant', content: '', error: msg,
          trace: state.ai.live ? state.ai.live.trace : [],
        });
        toast(msg, true);
      }
    } finally {
      clearTimeout(idleTimer);
      state.ai.busy = false;
      state.ai.live = null;
      state.ai.abort = null;
      if (state.ai.messages.length > 30) state.ai.messages = state.ai.messages.slice(-30);
      saveAiHistory();
      setAiBusyUi(false);
      paintAiMessages(true);
    }
  }

  // 分析页「AI 解读本场」入口
  function aiExplain() {
    const d = state.result;
    const f = d && d.fixture;
    if (!f || !f.home || !f.away) { toast('先运行一次比赛分析', true); return; }
    switchTab('ai');
    sendAiMessage('请解读当前对阵：' + f.home + ' vs ' + f.away +
      (state.params.neutral ? '（中立场）' : '') +
      '。请调用本地模型工具获取分析、球队档案与必要的赛前情报，给出胜平负倾向、最可能比分、总进球与双方进球判断、让球参考，并说明关键依据与风险点。');
  }

  // ---------------------------------------------------------------- AI 能力栈（提示词模板 / 术语库 / LangChain / 多模态 / Agent / RAG）
  // 后端：/api/ai/status（能力栈总览）+ /api/ai/prompts（模板列表）+ /api/ai/prompts/preview（变量渲染）
  // + /api/ai/glossary（术语搜索 / 详情）+ /api/ai/langchain/rag（LCEL 检索增强问答）。
  let asPromptTimer = null;
  let asGlossaryTimer = null;

  function aiStackShellHtml() {
    return '<div class="grid">' +
      '<section class="card span-12 as-card">' +
        '<div class="card-head ai-head">' +
          '<div class="card-title"><i></i>AI 能力栈 <span class="pill" id="asPill">读取中…</span></div>' +
          '<div class="ai-head-act">' +
            '<button class="rf-btn ghost" type="button" data-act="as-refresh">刷新</button>' +
          '</div>' +
        '</div>' +
        '<div class="as-stack" id="asStack"></div>' +
        '<div class="as-arch" id="asArch"></div>' +
      '</section>' +
      '<section class="card span-6 as-prompt-card">' +
        '<div class="card-head"><div class="card-title"><i></i>提示词模板工程</div>' +
          '<span class="card-note" id="asPromptCount"></span></div>' +
        '<div class="as-toolbar">' +
          '<input class="text-input" id="asPromptQ" spellcheck="false" autocomplete="off" placeholder="搜索模板名称、说明、内容…">' +
        '</div>' +
        '<div class="as-cats" id="asPromptCats"></div>' +
        '<div class="as-prompt-list" id="asPromptList"></div>' +
        '<div class="as-prompt-detail" id="asPromptDetail"></div>' +
      '</section>' +
      '<section class="card span-6 as-glossary-card">' +
        '<div class="card-head"><div class="card-title"><i></i>AI 术语库 · 名词解释</div>' +
          '<span class="card-note" id="asGlossaryCount"></span></div>' +
        '<div class="as-toolbar">' +
          '<input class="text-input" id="asGlossaryQ" spellcheck="false" autocomplete="off" placeholder="搜索术语，例如 RAG / Embedding / LCEL / Function Calling…">' +
        '</div>' +
        '<div class="as-cats" id="asGlossaryCats"></div>' +
        '<div class="as-glossary-list" id="asGlossaryList"></div>' +
        '<div class="as-glossary-detail" id="asGlossaryDetail"></div>' +
      '</section>' +
      '<section class="card span-12 as-rag-card">' +
        '<div class="card-head"><div class="card-title"><i></i>LangChain LCEL 检索增强问答（RAG）</div>' +
          '<span class="card-note" id="asRagNote"></span></div>' +
        '<div class="as-toolbar">' +
          '<input class="text-input" id="asRagQ" spellcheck="false" autocomplete="off" placeholder="例如：公平赔率怎么算？ / 这个系统的模型是怎么校准的？">' +
          '<button class="btn" type="button" data-act="as-rag-run">运行 LCEL 链</button>' +
        '</div>' +
        '<div class="as-rag-out" id="asRagOut"></div>' +
      '</section>' +
    '</div>';
  }

  function renderAiStack() {
    const host = $('#view-aistack');
    if (!host) return;
    if (!$('#asShell', host)) {
      host.innerHTML = aiStackShellHtml();
      const card = $('#view-aistack .as-card');
      if (card) card.id = 'asShell';
    }
    paintAiStack();
    if (!state.aiStack.loaded && !state.aiStack.loading) loadAiStack();
  }

  async function loadAiStack(force) {
    const st = state.aiStack;
    if (st.loading) return;
    st.loading = true;
    try {
      const [stack, prompts, glossary] = await Promise.all([
        api('/api/ai/status'),
        api('/api/ai/prompts'),
        api('/api/ai/glossary'),
      ]);
      st.stack = stack;
      st.prompts.items = prompts.items || [];
      st.prompts.categories = prompts.categories || [];
      st.prompts.stats = prompts.stats || null;
      st.glossary.items = glossary.items || [];
      st.glossary.categories = glossary.categories || [];
      st.glossary.stats = glossary.stats || null;
      st.loaded = true;
      if (!st.prompts.activeId && st.prompts.items.length) {
        selectPrompt(st.prompts.items[0].id);
      }
      if (!st.glossary.activeTerm && st.glossary.items.length) {
        loadGlossaryDetail(st.glossary.items[0].id);
      }
      if (force) toast('AI 能力栈已刷新');
    } catch (e) {
      toast('读取 AI 能力栈失败：' + e.message, true);
    } finally {
      st.loading = false;
      paintAiStack();
    }
  }

  function promptItemById(id) {
    return (state.aiStack.prompts.items || []).find((x) => x.id === id) || null;
  }

  function selectPrompt(id) {
    const st = state.aiStack;
    st.prompts.activeId = id || '';
    const item = promptItemById(id);
    st.promptVars = {};
    if (item) {
      (item.variables || []).forEach((k) => {
        st.promptVars[k] = (item.sample && item.sample[k] != null) ? String(item.sample[k]) : '';
      });
    }
    st.promptRendered = null;
    paintAiPrompts();
  }

  async function loadPrompts() {
    const p = state.aiStack.prompts;
    try {
      const qs = '?q=' + encodeURIComponent(p.q || '') + '&category=' + encodeURIComponent(p.category || '');
      const res = await api('/api/ai/prompts' + qs);
      p.items = res.items || [];
      p.categories = res.categories || p.categories;
      p.stats = res.stats || p.stats;
      if (!p.items.some((x) => x.id === p.activeId)) {
        selectPrompt(p.items.length ? p.items[0].id : '');
      }
    } catch (e) {
      toast('读取提示词模板失败：' + e.message, true);
    }
    paintAiPrompts();
  }

  async function renderPromptPreview() {
    const st = state.aiStack;
    const item = promptItemById(st.prompts.activeId);
    if (!item) return;
    const variables = {};
    Object.keys(st.promptVars).forEach((k) => {
      const inp = document.querySelector('#asPromptDetail [data-var="' + k + '"]');
      variables[k] = inp ? inp.value : (st.promptVars[k] || '');
      st.promptVars[k] = variables[k];
    });
    try {
      const r = await api('/api/ai/prompts/preview', { id: item.id, variables });
      st.promptRendered = r;
      paintAiPrompts();
    } catch (e) {
      toast('渲染预览失败：' + e.message, true);
    }
  }

  async function loadGlossary() {
    const g = state.aiStack.glossary;
    try {
      const qs = '?q=' + encodeURIComponent(g.q || '') + '&category=' + encodeURIComponent(g.category || '');
      const res = await api('/api/ai/glossary' + qs);
      g.items = res.items || [];
      g.categories = res.categories || g.categories;
      g.stats = res.stats || g.stats;
      if (!g.items.some((x) => x.id === g.activeTerm)) {
        g.activeTerm = g.items.length ? g.items[0].id : '';
        state.aiStack.glossaryDetail = null;
        if (g.activeTerm) loadGlossaryDetail(g.activeTerm);
      }
    } catch (e) {
      toast('读取 AI 术语库失败：' + e.message, true);
    }
    paintAiGlossary();
  }

  async function loadGlossaryDetail(key) {
    const g = state.aiStack.glossary;
    if (!key) return;
    g.activeTerm = key;
    try {
      const res = await api('/api/ai/glossary?term=' + encodeURIComponent(key) + '&limit=1');
      if (state.aiStack.glossary.activeTerm === key) {
        state.aiStack.glossaryDetail = res.detail || null;
      }
    } catch (e) {
      state.aiStack.glossaryDetail = null;
      toast('读取术语解释失败：' + e.message, true);
    }
    paintAiGlossary();
  }

  async function runLangchainRag() {
    const st = state.aiStack;
    const inp = $('#asRagQ');
    const q = String((inp && inp.value) || st.ragQ || '').trim();
    if (!q) { toast('先输入一个问题', true); return; }
    if (st.ragBusy) return;
    st.ragQ = q;
    st.ragBusy = true;
    st.ragResult = { loading: true, question: q };
    paintAiRag();
    try {
      const r = await api('/api/ai/langchain/rag', { question: q }, { timeout: 120000 });
      st.ragResult = r || null;
    } catch (e) {
      st.ragResult = { error: e.message || '调用失败', question: q };
    } finally {
      st.ragBusy = false;
      paintAiRag();
    }
  }

  function asCardHtml(title, tag, tagCls, rows, desc) {
    return '<div class="as-item">' +
      '<div class="as-item-head"><b>' + esc(title) + '</b>' +
        '<span class="pill ' + (tagCls || '') + '">' + esc(tag || '') + '</span></div>' +
      '<div class="as-item-rows">' + rows.map((r) =>
        '<div class="as-row"><span>' + esc(r[0]) + '</span><b>' + esc(String(r[1])) + '</b></div>').join('') + '</div>' +
      (desc ? '<div class="as-item-desc">' + esc(desc) + '</div>' : '') +
    '</div>';
  }

  function paintAiStack() {
    const pill = $('#asPill');
    const st = state.aiStack;
    const stack = st.stack;
    if (pill) {
      if (!stack) {
        pill.className = 'pill';
        pill.textContent = st.loading ? '读取中…' : '未加载';
      } else {
        pill.className = 'pill green';
        pill.textContent = '● ' + (stack.tools || 0) + ' 工具 · ' + (stack.intents || 0) +
          ' 意图 · ' + ((stack.prompts && stack.prompts.templates) || 0) + ' 模板 · ' +
          ((stack.glossary && stack.glossary.total) || 0) + ' 术语';
      }
    }
    paintAiStackCards(stack);
    paintAiPrompts();
    paintAiGlossary();
    paintAiRag();
  }

  function paintAiStackCards(stack) {
    const el = $('#asStack');
    if (!el) return;
    if (!stack) {
      el.innerHTML = '<div class="as-empty">读取能力栈状态…</div>';
      return;
    }
    const lg = stack.langgraph || {};
    const ag = stack.autogen || {};
    const rag = stack.rag || {};
    const lc = stack.langchain || {};
    const mm = stack.multimodal || {};
    const pt = stack.prompts || {};
    const gl = stack.glossary || {};
    const mmPillow = mm.pillow || {};
    const cards = [
      asCardHtml('提示词工程 Prompt Templates', pt.promptVersion || '—', 'green', [
        ['模板库版本', pt.libraryVersion || '—'],
        ['模板数量', (pt.templates || 0) + ' 个 / ' + ((pt.categories || []).length) + ' 类'],
        ['总字符 / 估算 tokens', (pt.chars || 0) + ' / ' + (pt.estimatedTokens || 0)],
        ['变量占位符', '{{ }} 转义 · {name} 变量'],
      ], '集中管理 Agent 系统提示词、分析计划、RAG 问答、AutoGen 审校、多模态转述、术语解释；支持变量渲染预览与 Token 估算。'),
      asCardHtml('RAG 检索增强生成', rag.ready ? '就绪' : '异常', rag.ready ? 'green' : 'red', [
        ['文档 / 切块', (rag.docs || 0) + ' 篇 / ' + (rag.chunks || 0) + ' 块'],
        ['检索算法', rag.rerank || 'BM25F'],
        ['索引状态', rag.stale ? '待重建' : '最新'],
      ], '本地「知识库」Markdown 分节切块 + CJK bigram / BM25F 字段加权检索；编排 retrieve 节点经 LangChain Runnable 调用。'),
      asCardHtml('Agent 编排', (stack.intents || 0) + ' 意图 · ' + (stack.tools || 0) + ' 工具', 'green', [
        ['LangGraph', lg.ready ? ('就绪 ' + (lg.version || '')) : '未安装'],
        ['AutoGen', ag.ready ? ('就绪 ' + (ag.version || '')) : '未安装'],
        ['默认引擎', aiEngineLabel(stack.default_engine)],
      ], stack.architecture || ''),
      asCardHtml('LangChain', lc.ready ? '就绪 ' + (lc.version || '') : '未安装', lc.ready ? 'green' : 'gold', [
        ['组件', (lc.components || []).join(' / ') || '—'],
        ['LCEL 链', lc.chain || '—'],
        ['BaseRetriever', 'FootballKBRetriever → knowledge_base.search'],
      ], 'langchain-core 真实接入：ChatPromptTemplate / RunnableLambda / StrOutputParser 组成 LCEL 链，BaseRetriever 适配本地 BM25F 知识库；依赖缺失时自动降级。'),
      asCardHtml('多模态 Multimodal', mm.ready ? '就绪' : '异常', mm.ready ? 'green' : 'red', [
        ['视觉模型', 'OpenAI 兼容 image_url'],
        ['图片限制', (mm.maxImages || 0) + ' 张 · ' + Math.round((mm.maxImageBytes || 0) / (1024 * 1024)) + 'MB · 边长 ' + (mm.maxSide || 0)],
        ['格式', (mm.mime || []).map((x) => String(x).split('/').pop().toUpperCase()).join(' / ')],
        ['Pillow 压缩', mmPillow.installed ? ('已安装 ' + (mmPillow.version || '')) : '未安装（不压缩）'],
      ], '图片 Base64 魔数校验 → Pillow 按需压缩 → 视觉模型转述 → 自动注入对话上下文；支持 PNG / JPEG / WEBP / GIF。'),
      asCardHtml('AI 名词解释 Glossary', (gl.total || 0) + ' 个术语', 'green', [
        ['分类', (gl.categories || []).map((c) => c.label || c.id).join(' / ') || '—'],
        ['Agent 工具', gl.tool || 'explain_ai_term'],
        ['知识库语料', '08-AI名词解释与术语表.md'],
      ], '本地结构化 AI 术语库：定义 / 原理解释 / 本系统应用 / 相关术语；提供搜索接口、Agent 工具与知识库检索语料。'),
    ];
    el.innerHTML = cards.join('');
    const arch = $('#asArch');
    if (arch) {
      arch.innerHTML = '<span class="pill">架构</span><span class="as-arch-text">' +
        esc(stack.architecture || '') + '</span>';
    }
  }

  function paintAiPrompts() {
    const p = state.aiStack.prompts;
    const count = $('#asPromptCount');
    if (count) {
      count.textContent = (p.stats ? ('v' + (p.stats.version || '') + ' · ') : '') +
        (p.items ? p.items.length : 0) + ' 个模板';
    }
    const cats = $('#asPromptCats');
    if (cats) {
      const all = [{ id: '', label: '全部', count: (p.stats && p.stats.total) || p.items.length }]
        .concat(p.categories || []);
      cats.innerHTML = all.map((c) =>
        '<button class="as-cat' + ((p.category || '') === (c.id || '') ? ' is-active' : '') +
        '" type="button" data-act="as-prompt-cat" data-cat="' + esc(c.id || '') + '">' +
        esc(c.label || c.id || '全部') + ' <i>' + (c.count != null ? c.count : '') + '</i></button>').join('');
    }
    const list = $('#asPromptList');
    if (list) {
      if (!p.items.length) {
        list.innerHTML = '<div class="as-empty">没有匹配的模板</div>';
      } else {
        list.innerHTML = p.items.map((t) =>
          '<button class="as-prompt-item' + (t.id === p.activeId ? ' is-active' : '') +
          '" type="button" data-act="as-prompt-open" data-id="' + esc(t.id) + '">' +
            '<span class="as-prompt-item-head"><b>' + esc(t.name) + '</b>' +
              '<code>' + esc(t.id) + '</code></span>' +
            '<span class="as-prompt-item-meta">v' + esc(t.version || '') + ' · ' + esc(t.categoryLabel || t.category || '') +
              ' · ' + esc(String(t.chars || 0)) + ' 字 · ~' + esc(String(t.estimatedTokens || 0)) + ' tokens' +
              ((t.variables || []).length ? ' · 变量 ' + esc(t.variables.join(', ')) : '') + '</span>' +
          '</button>').join('');
      }
    }
    paintAiPromptDetail();
  }

  function paintAiPromptDetail() {
    const el = $('#asPromptDetail');
    if (!el) return;
    const st = state.aiStack;
    const item = promptItemById(st.prompts.activeId);
    if (!item) {
      el.innerHTML = '<div class="as-empty">选择上方模板查看说明与渲染预览</div>';
      return;
    }
    const vars = item.variables || [];
    const rendered = st.promptRendered && st.promptRendered.id === item.id ? st.promptRendered : null;
    const varInputs = vars.length
      ? '<div class="as-var-grid">' + vars.map((k) =>
          '<label class="as-var"><span>' + esc(k) + '</span>' +
          '<textarea class="text-input" rows="2" data-var="' + esc(k) + '" spellcheck="false">' +
            esc(st.promptVars[k] != null ? st.promptVars[k] : '') + '</textarea></label>').join('') + '</div>'
      : '<div class="as-empty">该模板没有变量占位符</div>';
    const previewText = rendered ? rendered.content : (item.preview || item.content || '');
    const meta = rendered
      ? ('渲染结果 · ' + rendered.chars + ' 字 · 约 ' + rendered.estimatedTokens + ' tokens')
      : ('示例预览（使用模板内置 sample）· ' + (item.chars || 0) + ' 字');
    el.innerHTML = '<div class="as-detail-head"><b>' + esc(item.name) + '</b>' +
        '<span class="pill">v' + esc(item.version || '') + '</span>' +
        '<span class="pill">' + esc(item.categoryLabel || item.category || '') + '</span>' +
        '<code>' + esc(item.id) + '</code></div>' +
      '<div class="as-detail-desc">' + esc(item.description || '') + '</div>' +
      '<div class="as-detail-tags">' + (item.tags || []).map((t) => '<span class="ai-ref-chip">' + esc(t) + '</span>').join('') + '</div>' +
      '<div class="as-var-title">变量与渲染预览</div>' + varInputs +
      '<div class="as-detail-act">' +
        '<button class="rf-btn" type="button" data-act="as-prompt-render">渲染预览</button>' +
        '<button class="rf-btn ghost" type="button" data-act="as-prompt-reset">恢复示例值</button>' +
        '<span class="as-preview-meta" id="asPreviewMeta">' + esc(meta) + '</span>' +
      '</div>' +
      '<pre class="as-preview" id="asPreview">' + esc(previewText) + '</pre>' +
      '<details class="as-raw"><summary>查看模板原文（' + (item.chars || 0) + ' 字）</summary><pre>' +
        esc(item.content || '') + '</pre></details>';
  }

  function paintAiGlossary() {
    const g = state.aiStack.glossary;
    const count = $('#asGlossaryCount');
    if (count) {
      count.textContent = (g.stats ? ('共 ' + (g.stats.total || 0) + ' 个术语 · ') : '') +
        g.items.length + ' 个匹配';
    }
    const cats = $('#asGlossaryCats');
    if (cats) {
      const all = [{ id: '', label: '全部', count: (g.stats && g.stats.total) || g.items.length }]
        .concat(g.categories || []);
      cats.innerHTML = all.map((c) =>
        '<button class="as-cat' + ((g.category || '') === (c.id || '') ? ' is-active' : '') +
        '" type="button" data-act="as-glossary-cat" data-cat="' + esc(c.id || '') + '">' +
        esc(c.label || c.id || '全部') + ' <i>' + (c.count != null ? c.count : '') + '</i></button>').join('');
    }
    const list = $('#asGlossaryList');
    if (list) {
      if (!g.items.length) {
        list.innerHTML = '<div class="as-empty">没有匹配的术语，试试 RAG / Agent / 多模态 / LangChain</div>';
      } else {
        list.innerHTML = g.items.map((t) =>
          '<button class="as-term' + (t.id === g.activeTerm ? ' is-active' : '') +
          '" type="button" data-act="as-glossary-open" data-term="' + esc(t.id) + '">' +
            '<span class="as-term-head"><b>' + esc(t.term) + '</b><em>' + esc(t.en || '') + '</em></span>' +
            '<span class="as-term-def">' + esc(t.definition || '') + '</span>' +
            '<span class="as-term-meta">' + esc(t.categoryLabel || t.category || '') + '</span>' +
          '</button>').join('');
      }
    }
    const detail = $('#asGlossaryDetail');
    if (detail) {
      const d = state.aiStack.glossaryDetail;
      if (!d || !d.found) {
        detail.innerHTML = '<div class="as-empty">点击术语查看解释：定义、原理解析、在本系统中的应用与相关术语。</div>';
      } else {
        const rel = Array.isArray(d.related) ? d.related : [];
        detail.innerHTML = '<div class="ai-md as-glossary-md">' + md(d.markdown || '') + '</div>' +
          (rel.length
            ? '<div class="as-glossary-related"><b>相关术语：</b>' + rel.map((r) =>
                '<button class="as-rel-chip" type="button" data-act="as-glossary-open" data-term="' +
                esc(r.id || r.term) + '">' + esc(r.term || '') + '</button>').join('') + '</div>'
            : '');
      }
    }
  }

  function paintAiRag() {
    const el = $('#asRagOut');
    const note = $('#asRagNote');
    const st = state.aiStack;
    const stack = st.stack || {};
    const lc = stack.langchain || {};
    if (note) {
      note.textContent = lc.ready
        ? 'LCEL：ChatPromptTemplate | RunnableLambda | StrOutputParser · Retriever 基于 BM25F'
        : 'langchain-core 未安装：自动回退标准库实现';
    }
    if (!el) return;
    const r = st.ragResult;
    if (!r) {
      el.innerHTML = '<div class="as-empty">输入概念 / 口径问题，后端会先用 LangChain BaseRetriever 检索本地知识库，再通过 LCEL 链（ChatPromptTemplate | RunnableLambda | StrOutputParser）调用大模型回答。</div>';
      return;
    }
    if (r.loading) {
      el.innerHTML = '<div class="as-empty"><span class="spinner"></span> 正在运行 LCEL 链：检索知识库 → 组装提示词 → 调用模型…</div>';
      return;
    }
    if (r.error && !r.answer && !r.engine) {
      el.innerHTML = '<div class="error-box">' + esc(r.error) + '</div>';
      return;
    }
    const hits = Array.isArray(r.hits) ? r.hits : [];
    const tags = [];
    if (r.version) tags.push('langchain-core ' + r.version);
    if (r.ms != null) tags.push(r.ms + ' ms');
    const hitsHtml = hits.length
      ? '<div class="as-rag-hits"><b>Retriever 命中：</b>' + hits.map((h) =>
          '<span class="ai-ref-chip" title="' + esc(h.snippet || '') + '">' +
            esc((h.title || h.doc || '') + (h.heading && h.heading !== h.title ? ' / ' + h.heading : '')) +
            (h.score != null ? ' · ' + Number(h.score).toFixed(2) : '') + '</span>').join('') + '</div>'
      : '<div class="as-rag-hits">Retriever 无命中</div>';
    el.innerHTML = '<div class="as-rag-meta"><span class="pill ' + (r.engine === 'langchain-lcel' ? 'green' : 'gold') + '">' +
        esc(r.engine || '未知引擎') + '</span>' +
      tags.map((t) => '<span class="pill">' + esc(t) + '</span>').join('') +
      (r.error ? '<span class="pill red">' + esc(r.error) + '</span>' : '') + '</div>' +
      hitsHtml +
      '<div class="ai-md as-rag-answer">' + md(r.answer || '') + '</div>';
  }

  // ---------------------------------------------------------------- 知识库（RAG 文档管理）
  // 后端：knowledge_base.py（Markdown 分节切块 + CJK bigram/BM25F 字段加权检索 + 短语/同义词 + 索引持久化）。
  // 前端：左侧检索/文档列表，右侧 Markdown 编辑器；保存/删除后自动重建索引。
  function kbShellHtml() {
    return '<div class="grid">' +
      '<section class="card span-12 kb-card">' +
        '<div class="card-head ai-head">' +
          '<div class="card-title"><i></i>本地知识库 · RAG <span class="pill" id="kbPill">读取中…</span></div>' +
          '<div class="ai-head-act">' +
            '<button class="rf-btn" type="button" data-act="kb-new">新建文档</button>' +
            '<button class="rf-btn ghost" type="button" data-act="kb-rebuild">重建索引</button>' +
            '<button class="rf-btn ghost" type="button" data-act="kb-refresh">刷新</button>' +
          '</div>' +
        '</div>' +
        '<div class="kb-stack" id="kbStack"></div>' +
        '<div class="kb-layout">' +
          '<div class="kb-side">' +
            '<div class="kb-search">' +
              '<input class="text-input" id="kbSearchInput" spellcheck="false" autocomplete="off" ' +
                'placeholder="检索知识库，例如：公平赔率 / 联赛强度 / RAG">' +
              '<button class="btn" type="button" data-act="kb-search">检索</button>' +
            '</div>' +
            '<div class="kb-results" id="kbResults" hidden></div>' +
            '<div class="kb-docs" id="kbDocs"></div>' +
          '</div>' +
          '<div class="kb-main" id="kbEditor"></div>' +
        '</div>' +
      '</section>' +
    '</div>';
  }

  function renderKb() {
    const host = $('#view-kb');
    if (!host) return;
    if (!$('#kbShell', host)) {
      host.innerHTML = kbShellHtml();
      const card = $('#view-kb .kb-card');
      if (card) card.id = 'kbShell';
      paintKbEditor(null);
    }
    paintKb();
    if (!state.kb.loaded && !state.kb.loading) loadKb();
  }

  let kbLoadReq = null;
  async function loadKb() {
    if (kbLoadReq) return kbLoadReq;
    state.kb.loading = true;
    paintKb();
    kbLoadReq = (async () => {
      try {
        const [docsRes, stack] = await Promise.all([
          api('/api/kb/docs'),
          api('/api/ai/status').catch(() => null),
        ]);
        state.kb.docs = Array.isArray(docsRes.docs) ? docsRes.docs : [];
        state.kb.status = docsRes.status || null;
        if (stack) state.kb.stack = stack;
        state.kb.loaded = true;
      } catch (e) {
        state.kb.loaded = false;
        toast('读取知识库失败：' + e.message, true);
      } finally {
        state.kb.loading = false;
        kbLoadReq = null;
      }
      paintKb();
      return state.kb;
    })();
    return kbLoadReq;
  }

  function paintKb() {
    const pill = $('#kbPill');
    if (!pill) return;
    const st = state.kb.status;
    const stack = state.kb.stack || (state.ai.config && state.ai.config.stack) || {};
    if (state.kb.loading && !state.kb.loaded) {
      pill.className = 'pill';
      pill.textContent = '读取中…';
      pill.title = '';
    } else if (st) {
      pill.className = 'pill ' + (st.stale ? 'gold' : 'green');
      pill.textContent = '● ' + (st.docs || 0) + ' 篇 · ' + (st.chunks || 0) + ' 块' +
        (st.stale ? ' · 待重建' : '');
      pill.title = '索引构建时间：' + (st.builtAt || '—') + '\n索引文件：' + (st.indexFile || '');
    } else {
      pill.className = 'pill';
      pill.textContent = state.kb.loaded ? '暂无索引' : '未加载';
      pill.title = '';
    }
    paintKbStack(stack);
    paintKbDocs();
    paintKbResults();
  }

  function paintKbStack(stack) {
    const el = $('#kbStack');
    if (!el) return;
    stack = stack || {};
    const st = state.kb.status || {};
    const lg = stack.langgraph || {};
    const ag = stack.autogen || {};
    const rag = stack.rag || {};
    const lc = stack.langchain || {};
    const mm = stack.multimodal || {};
    const pt = stack.prompts || {};
    const gl = stack.glossary || {};
    const bits = [];
    bits.push('<span class="pill ' + (st.stale ? 'gold' : 'green') + '">RAG 索引 ' +
      esc(String(st.docs != null ? st.docs : (rag.docs || 0))) + ' 篇 / ' +
      esc(String(st.chunks != null ? st.chunks : (rag.chunks || 0))) + ' 块</span>');
    if (st.builtAt) bits.push('<span class="pill">构建于 ' + esc(st.builtAt) + '</span>');
    if (st.rerank) bits.push('<span class="pill">检索 ' + esc(st.rerank) + '</span>');
    bits.push('<span class="pill ' + (lg.ready ? 'green' : 'red') + '">LangGraph ' +
      (lg.ready ? esc(lg.version || '已就绪') : '未安装') + '</span>');
    bits.push('<span class="pill ' + (ag.ready ? 'green' : 'red') + '">AutoGen ' +
      (ag.ready ? esc(ag.version || '已就绪') : '未安装') + '</span>');
    bits.push('<span class="pill ' + (lc.ready ? 'green' : 'red') + '">LangChain ' +
      (lc.ready ? esc(lc.version || '已就绪') : '未安装') + '</span>');
    bits.push('<span class="pill ' + (mm.ready ? 'green' : 'gold') + '">多模态 ' +
      (mm.ready ? '图片理解' : '关闭') + '</span>');
    bits.push('<span class="pill">提示词模板 ' + esc(String(pt.templates || 0)) + '</span>');
    bits.push('<span class="pill">AI 术语 ' + esc(String(gl.total || 0)) + '</span>');
    bits.push('<span class="pill">工具 ' + esc(String(stack.tools || 0)) + ' · 意图 ' + esc(String(stack.intents || 0)) + '</span>');
    if (stack.default_engine) {
      bits.push('<span class="pill">默认引擎 ' + esc(aiEngineLabel(stack.default_engine)) + '</span>');
    }
    const dirs = [];
    if (st.kbDir) dirs.push('文档目录：' + st.kbDir);
    if (st.indexFile) dirs.push('索引文件：' + st.indexFile);
    el.innerHTML = '<div class="kb-stack-row">' + bits.join('') + '</div>' +
      (dirs.length ? '<div class="kb-stack-dirs">' + esc(dirs.join(' · ')) + '</div>' : '');
  }

  function paintKbDocs() {
    const el = $('#kbDocs');
    if (!el) return;
    if (state.kb.loading && !state.kb.loaded) {
      el.innerHTML = '<div class="kb-empty">读取文档列表…</div>';
      return;
    }
    const docs = state.kb.docs || [];
    if (!docs.length) {
      el.innerHTML = '<div class="kb-empty">知识库还没有文档。点右上角「新建文档」，或把 Markdown 放进项目的「知识库」目录后点「重建索引」。</div>';
      return;
    }
    el.innerHTML = '<div class="kb-docs-title">文档（' + docs.length + '）</div>' +
      docs.map((d) => {
        const active = state.kb.editingId === d.id ? ' is-active' : '';
        return '<button class="kb-doc' + active + '" type="button" data-act="kb-open" data-id="' + esc(d.id) + '">' +
          '<span class="kb-doc-title">' + esc(d.title || d.id) + '</span>' +
          '<span class="kb-doc-meta">' + (d.readonly ? '只读 · ' : '') +
            esc(String(d.chars || 0)) + ' 字 · ' + esc(String(d.chunks || 0)) + ' 块</span>' +
        '</button>';
      }).join('');
  }

  function paintKbResults() {
    const el = $('#kbResults');
    if (!el) return;
    const res = state.kb.results;
    if (!res) { el.hidden = true; el.innerHTML = ''; return; }
    el.hidden = false;
    if (res.loading) {
      el.innerHTML = '<div class="kb-results-head">检索「' + esc(res.query || '') + '」中…</div>';
      return;
    }
    const hits = res.hits || [];
    if (!hits.length) {
      el.innerHTML = '<div class="kb-results-head">检索「' + esc(res.query || '') + '」· ' +
        (res.error ? '失败：' + esc(res.error) : '无命中') + '</div>';
      return;
    }
    el.innerHTML = '<div class="kb-results-head">检索「' + esc(res.query || '') + '」· ' + hits.length + ' 条命中</div>' +
      hits.map((h) => '<div class="kb-hit">' +
        '<div class="kb-hit-head"><b>' + esc(h.title || h.doc || '') + '</b>' +
          (h.heading && h.heading !== h.title ? '<span>/ ' + esc(h.heading) + '</span>' : '') +
          '<span class="kb-hit-score">' + esc(Number(h.score || 0).toFixed(2)) + '</span>' +
        '</div>' +
        '<div class="kb-hit-snip">' + esc(h.snippet || '') + '</div>' +
        '<button class="rf-btn ghost" type="button" data-act="kb-open" data-id="' + esc(h.doc || '') + '">打开文档</button>' +
      '</div>').join('');
  }

  function paintKbEditor(doc) {
    const el = $('#kbEditor');
    if (!el) return;
    const id = state.kb.editingId;
    if (!id) {
      el.innerHTML = '<div class="kb-placeholder">' +
        '<div class="kb-placeholder-title">本地知识库（RAG）</div>' +
        '<p>知识库是本地 Markdown 文档，保存在项目 <code>知识库/</code> 目录。AI 助手每次回答前会先检索这里最相关的片段并注入上下文，回答里用 <code>[来源: 文档标题]</code> 标注引用。</p>' +
        '<p>可以在这里直接新建 / 编辑文档，也可以把 Markdown 文件放进 <code>知识库/</code> 目录后点「重建索引」。删除的文档会移入 <code>数据/回收站/</code>，可手动找回。</p>' +
        '<p>左侧可以测试检索效果：输入问题关键词查看 BM25 命中的片段与得分。</p>' +
      '</div>';
      return;
    }
    const isNew = id === '__new__';
    const ro = !isNew && !!state.kb.readonly;
    const title = isNew ? '' : (doc && doc.title != null ? doc.title : '');
    const content = isNew ? '' : (doc && doc.content != null ? doc.content : '');
    el.innerHTML = '<div class="kb-ed">' +
      '<div class="kb-ed-head">' +
        '<span class="kb-ed-tag">' + (isNew ? '新建文档' : (ro ? '系统文档 · 只读' : '编辑文档')) + '</span>' +
        (!isNew ? '<code class="kb-ed-id">' + esc(id) + '</code>' : '') +
        ((doc && doc.chars && !isNew) ? '<span class="kb-ed-chars">' + esc(String(doc.chars)) + ' 字</span>' : '') +
      '</div>' +
      '<input class="text-input kb-title-input" id="kbTitle" maxlength="80" spellcheck="false" ' +
        'placeholder="文档标题（如：竞彩返还率口径）" value="' + esc(title) + '"' + (ro ? ' disabled' : '') + '>' +
      '<textarea class="kb-textarea" id="kbContent" spellcheck="false" ' +
        'placeholder="用 Markdown 写文档内容，建议用 ## 小节标题组织；AI 检索时会按小节切块。"' +
        (ro ? ' readonly' : '') + '>' + esc(content) + '</textarea>' +
      '<div class="kb-ed-act">' +
        (ro
          ? '<span class="kb-ed-hint">只读系统文档：可在项目根目录修改 README.md；如需扩展请「新建文档」。</span>'
          : '<button class="rf-btn" type="button" data-act="kb-save">' + (isNew ? '保存并建索引' : '保存修改') + '</button>') +
        '<button class="rf-btn ghost" type="button" data-act="kb-cancel">关闭</button>' +
        (!isNew && !ro ? '<button class="rf-btn ghost kb-del" type="button" data-act="kb-del" data-id="' + esc(id) + '">删除文档</button>' : '') +
        '<span class="ai-cfg-status" id="kbEditStatus"></span>' +
      '</div>' +
    '</div>';
  }

  async function kbOpen(id) {
    if (!id) return;
    try {
      const doc = await api('/api/kb/doc?id=' + encodeURIComponent(id));
      state.kb.editingId = doc.id || id;
      state.kb.readonly = !!doc.readonly;
      paintKbEditor(doc);
      paintKbDocs();
      const el = $('#kbEditor');
      if (el && el.scrollIntoView) el.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    } catch (e) {
      toast('打开文档失败：' + e.message, true);
    }
  }

  function kbNew() {
    state.kb.editingId = '__new__';
    state.kb.readonly = false;
    paintKbEditor(null);
    paintKbDocs();
    const t = $('#kbTitle');
    if (t) t.focus();
  }

  async function kbSave() {
    const titleEl = $('#kbTitle');
    const contentEl = $('#kbContent');
    const status = $('#kbEditStatus');
    if (!titleEl || !contentEl) return;
    const title = titleEl.value.trim();
    const content = contentEl.value;
    if (content.trim().length < 10) {
      if (status) { status.className = 'ai-cfg-status err'; status.textContent = '内容太短（至少 10 个字）'; }
      toast('内容太短（至少 10 个字）', true);
      return;
    }
    const btn = $('[data-act="kb-save"]');
    if (btn) btn.disabled = true;
    if (status) { status.className = 'ai-cfg-status'; status.textContent = '保存并重建索引中…'; }
    const isNew = state.kb.editingId === '__new__';
    const body = { title: title, content: content };
    if (!isNew) body.id = state.kb.editingId;
    try {
      const r = await api('/api/kb/add', body);
      state.kb.editingId = r.id || state.kb.editingId;
      state.kb.readonly = false;
      if (r.status) state.kb.status = r.status;
      toast('已保存：' + (r.title || title || state.kb.editingId) +
        (r.chunks != null ? '（' + r.chunks + ' 块）' : ''));
      await loadKb();
      try {
        const doc = await api('/api/kb/doc?id=' + encodeURIComponent(state.kb.editingId));
        paintKbEditor(doc);
      } catch (e) {
        paintKbEditor(null);
      }
      paintKbDocs();
    } catch (e) {
      if (status) { status.className = 'ai-cfg-status err'; status.textContent = '保存失败：' + e.message; }
      toast('保存失败：' + e.message, true);
      if (btn) btn.disabled = false;
    }
  }

  async function kbDelete(id) {
    if (!id) return;
    if (!confirm('确定删除文档「' + id + '」？\n删除后会移入「数据/回收站/」，并立即重建索引。')) return;
    try {
      const r = await api('/api/kb/delete', { id: id });
      if (r.status) state.kb.status = r.status;
      state.kb.editingId = '';
      state.kb.readonly = false;
      if (state.kb.results) {
        const kept = (state.kb.results.hits || []).filter((h) => h.doc !== id);
        state.kb.results = Object.assign({}, state.kb.results, { hits: kept });
      }
      toast('已删除文档并重建索引' + (r.recycledTo ? '（已移入回收站）' : ''));
      await loadKb();
      paintKbEditor(null);
    } catch (e) {
      toast('删除失败：' + e.message, true);
    }
  }

  async function kbRebuild() {
    const btn = $('[data-act="kb-rebuild"]');
    if (btn) { btn.disabled = true; btn.textContent = '重建中…'; }
    try {
      const st = await api('/api/kb/rebuild', {});
      state.kb.status = st;
      toast('索引已重建：' + (st.docs || 0) + ' 篇文档 / ' + (st.chunks || 0) + ' 个片段');
      await loadKb();
    } catch (e) {
      toast('重建索引失败：' + e.message, true);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '重建索引'; }
    }
  }

  let kbSearchSeq = 0;
  async function kbSearch() {
    const inp = $('#kbSearchInput');
    if (!inp) return;
    const q = inp.value.trim();
    state.kb.searchQ = q;
    if (!q) {
      state.kb.results = null;
      paintKbResults();
      return;
    }
    const seq = ++kbSearchSeq;
    state.kb.results = { loading: true, query: q, hits: [] };
    paintKbResults();
    try {
      const r = await api('/api/kb/search?q=' + encodeURIComponent(q) + '&k=5');
      if (seq !== kbSearchSeq) return;
      state.kb.results = { loading: false, query: q, hits: Array.isArray(r.hits) ? r.hits : [] };
    } catch (e) {
      if (seq !== kbSearchSeq) return;
      state.kb.results = { loading: false, query: q, hits: [], error: e.message };
      toast('检索失败：' + e.message, true);
    }
    paintKbResults();
  }

  // ---------------------------------------------------------------- 极简安全 Markdown
  // 先整体转义，再只生成白名单标签；模型输出里的原始 HTML 一律按纯文本显示。
  function aiInline(raw) {
    let s = esc(raw);
    const codes = [];
    s = s.replace(/`([^`\n]+)`/g, (m, c) => {
      codes.push(c);
      return '\u0000C' + (codes.length - 1) + '\u0000';
    });
    s = s.replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g,
      (m, text, url) => '<a href="' + url + '" target="_blank" rel="noopener noreferrer">' + text + '</a>');
    s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/__([^_\n]+)__/g, '<strong>$1</strong>');
    s = s.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, '$1<em>$2</em>');
    s = s.replace(/\u0000C(\d+)\u0000/g, (m, i) => '<code>' + codes[Number(i)] + '</code>');
    return s;
  }

  function md(src) {
    const lines = String(src == null ? '' : src).replace(/\r\n?/g, '\n').split('\n');
    const out = [];
    const n = lines.length;
    const isTableSep = (l) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(l);
    const isBlockStart = (l, k) => /^(#{1,4}\s|```|\s*[-*+]\s+|\s*\d+[.、)]\s+|\s*>\s?)/.test(l) ||
      /^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(l) ||
      (l.indexOf('|') >= 0 && k + 1 < n && isTableSep(lines[k + 1]));
    let i = 0;
    while (i < n) {
      const line = lines[i];
      if (!line.trim()) { i += 1; continue; }
      // 代码块
      if (/^```/.test(line.trim())) {
        const buf = [];
        i += 1;
        while (i < n && !/^```/.test(lines[i].trim())) { buf.push(lines[i]); i += 1; }
        if (i < n) i += 1;
        out.push('<pre class="ai-code"><code>' + esc(buf.join('\n')) + '</code></pre>');
        continue;
      }
      // 标题（# → h2，页面 h1 留给品牌）
      const hm = /^(#{1,4})\s+(.+)$/.exec(line);
      if (hm) {
        const lvl = Math.min(hm[1].length + 1, 4);
        out.push('<h' + lvl + ' class="ai-h">' + aiInline(hm[2].trim()) + '</h' + lvl + '>');
        i += 1;
        continue;
      }
      // 分隔线
      if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
        out.push('<hr class="ai-hr">');
        i += 1;
        continue;
      }
      // 引用块
      if (/^\s*>\s?/.test(line)) {
        const buf = [];
        while (i < n && /^\s*>\s?/.test(lines[i])) {
          buf.push(lines[i].replace(/^\s*>\s?/, ''));
          i += 1;
        }
        out.push('<blockquote class="ai-quote">' + md(buf.join('\n')) + '</blockquote>');
        continue;
      }
      // 表格
      if (line.indexOf('|') >= 0 && i + 1 < n && isTableSep(lines[i + 1])) {
        const parseRow = (l) => l.trim().replace(/^\|/, '').replace(/\|$/, '')
          .split('|').map((c) => c.trim());
        const head = parseRow(line);
        const aligns = parseRow(lines[i + 1]).map((c) =>
          (/^:-+:$/.test(c) ? 'center' : (/-+:$/.test(c) ? 'right' : '')));
        i += 2;
        const rows = [];
        while (i < n && lines[i].indexOf('|') >= 0 && lines[i].trim()) {
          rows.push(parseRow(lines[i]));
          i += 1;
        }
        const cell = (tag, txt, k) => '<' + tag +
          (aligns[k] ? ' style="text-align:' + aligns[k] + '"' : '') + '>' + aiInline(txt) + '</' + tag + '>';
        const th = head.map((c, k) => cell('th', c, k)).join('');
        const tb = rows.map((r) => '<tr>' + head.map((_, k) => cell('td', r[k] || '', k)).join('') + '</tr>').join('');
        out.push('<div class="ai-table-wrap"><table class="ai-md-table"><thead><tr>' + th +
          '</tr></thead><tbody>' + tb + '</tbody></table></div>');
        continue;
      }
      // 无序列表
      if (/^\s*[-*+]\s+/.test(line)) {
        const items = [];
        while (i < n && /^\s*[-*+]\s+/.test(lines[i])) {
          items.push('<li>' + aiInline(lines[i].replace(/^\s*[-*+]\s+/, '')) + '</li>');
          i += 1;
        }
        out.push('<ul class="ai-ul">' + items.join('') + '</ul>');
        continue;
      }
      // 有序列表
      if (/^\s*\d+[.、)]\s+/.test(line)) {
        const items = [];
        while (i < n && /^\s*\d+[.、)]\s+/.test(lines[i])) {
          items.push('<li>' + aiInline(lines[i].replace(/^\s*\d+[.、)]\s+/, '')) + '</li>');
          i += 1;
        }
        out.push('<ol class="ai-ol">' + items.join('') + '</ol>');
        continue;
      }
      // 段落：连续非块起始行合并
      const buf = [line];
      i += 1;
      while (i < n && lines[i].trim() && !isBlockStart(lines[i], i)) {
        buf.push(lines[i]);
        i += 1;
      }
      out.push('<p class="ai-p">' + buf.map((l) => aiInline(l.trim())).join('<br>') + '</p>');
    }
    return out.join('');
  }

  // ---------------------------------------------------------------- 事件
  function bind() {
    $('#datasetSelect').addEventListener('change', (e) => {
      state.params.dataFile = e.target.value;
      paintDatasetMeta(e.target.value);
      // 不重置对阵：两队在新数据里都有就沿用，缺了后端会自动换
      runAnalysis();
      if (state.tab === 'data') renderData(true);
    });
    // ---- 球队搜索框 ----
    ['home', 'away'].forEach((side) => {
      const input = $('#' + side + 'Input');
      const caret = $('#' + side + 'Caret');
      const menu = $('#' + side + 'Menu');
      input.addEventListener('focus', () => openMenu(side, ''));
      input.addEventListener('input', () => openMenu(side, input.value));
      input.addEventListener('blur', () => {
        setTimeout(() => {
          closeMenus();
          const typed = input.value.trim();
          if (typed === (state.params[side] || '')) return;
          // 输了完整队名就直接认，否则恢复原值，避免输入框和实际对阵对不上
          const hit = (state.teams || []).find((t) => t.toLowerCase() === typed.toLowerCase());
          if (hit) chooseTeam(side, hit);
          else input.value = state.params[side] || '';
        }, 130);
      });
      input.addEventListener('keydown', (e) => {
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
          if (!menu.classList.contains('open')) { openMenu(side, input.value); return; }
          e.preventDefault();
          const n = menuOptions(side).length;
          if (!n) return;
          const i = cursorIndex(side);
          const next = e.key === 'ArrowDown' ? i + 1 : (i <= 0 ? n - 1 : i - 1);
          highlightMenu(side, next);
        } else if (e.key === 'Enter') {
          e.preventDefault();
          const i = cursorIndex(side);
          const pick = menuOptions(side)[i >= 0 ? i : 0];
          if (pick) chooseTeam(side, pick.dataset.team);
        } else if (e.key === 'Escape') {
          closeMenus();
          input.blur();
        }
      });
      caret.addEventListener('click', () => {
        if (menu.classList.contains('open')) { closeMenus(); return; }
        input.focus();
        openMenu(side, '');
      });
      // 用 mousedown：比 blur 早，避免菜单先关掉点不到
      menu.addEventListener('mousedown', (e) => {
        const opt = e.target.closest('.team-option');
        if (!opt) return;
        e.preventDefault();
        chooseTeam(opt.dataset.side, opt.dataset.team);
      });
    });

    $('#swapBtn').addEventListener('click', () => {
      const h = state.params.home;
      state.params.home = state.params.away;
      state.params.away = h;
      const hi = $('#homeInput');
      const ai = $('#awayInput');
      const hv = hi.value;
      hi.value = ai.value;
      ai.value = hv;
      renderAdj();
      runAnalysis();
    });

    // ---- 添加球队：本队固定，一行一场比赛 ----
    renderTaRows(1);
    $('#teamAddRow').addEventListener('click', () => addTaRow());
    $('#teamAddSave').addEventListener('click', saveTeamAdd);
    $('#teamAddName').addEventListener('input', updateTaHint);
    $('#teamAddName').addEventListener('keydown', (e) => {
      if (e.key !== 'Enter') return;
      e.preventDefault();
      const first = $('#teamAddRows .ta-opp');
      if (first) first.focus();
      else addTaRow();
    });
    $('#teamAddRows').addEventListener('click', (e) => {
      const del = e.target.closest('.ta-del');
      if (!del) return;
      del.closest('.ta-row').remove();
      if (!$('#teamAddRows').children.length) addTaRow();
      updateTaHint();
    });
    // 行内回车 = 整表存库（与补录表单一致）
    $('#teamAddRows').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); saveTeamAdd(); }
    });

    // ---- 赛前修正 ----
    ['adjHomePresets', 'adjAwayPresets'].forEach((id) => {
      $('#' + id).addEventListener('click', (e) => {
        const btn = e.target.closest('.adj-preset');
        if (!btn) return;
        const a = adjSide(btn.dataset.side);
        if (a.picks[btn.dataset.id]) delete a.picks[btn.dataset.id];
        else a.picks[btn.dataset.id] = 1;
        renderAdj();
        schedule(120);
      });
    });
    const adjSlider = (side, key, id) => {
      $('#' + id).addEventListener('input', (e) => {
        adjSide(side)[key] = parseFloat(e.target.value);
        renderAdj();
        schedule(150);
      });
    };
    adjSlider('home', 'att', 'homeAtt');
    adjSlider('home', 'def', 'homeDef');
    adjSlider('away', 'att', 'awayAtt');
    adjSlider('away', 'def', 'awayDef');
    $('#adjHomeReset').addEventListener('click', () => { resetAdj('home'); schedule(120); });
    $('#adjAwayReset').addEventListener('click', () => { resetAdj('away'); schedule(120); });

    // ---- 实力榜：点表头换排序，点球队看详情 ----
    $('#view-rank').addEventListener('click', (e) => {
      const btn = e.target.closest('.sort-h');
      if (btn) {
        if (!state.result) return;
        const key = btn.dataset.sort;
        const s = state.rankSort;
        if (s.key === key) {
          s.desc = !s.desc;
        } else {
          const col = RANK_COLS.find((c) => c.key === key);
          s.key = key;
          s.desc = col ? col.desc : true;
        }
        renderRank(state.result.rank, state.result.meta);
        return;
      }
      const clearBtn = e.target.closest('.rank-clear');
      if (clearBtn) {
        state.rankQuery = '';
        const input = $('#rankSearch');
        if (input) { input.value = ''; input.focus(); }
        renderRankRows();
        return;
      }
      const row = e.target.closest('.rank-row[data-team]');
      if (row) openTeam(row.dataset.team);
    });

    // ---- 实力榜：搜索球队 ----
    $('#view-rank').addEventListener('input', (e) => {
      if (e.target.id !== 'rankSearch') return;
      state.rankQuery = e.target.value;
      renderRankRows();
    });
    $('#view-rank').addEventListener('keydown', (e) => {
      if (e.target.id !== 'rankSearch') return;
      if (e.key === 'Enter') {
        e.preventDefault();
        const first = $('#rankList .rank-row[data-team]');
        if (first) openTeam(first.dataset.team);
      } else if (e.key === 'Escape') {
        e.preventDefault();
        if ($('#teamModal').classList.contains('show')) return;   // 弹窗开着时 Esc 只关弹窗
        e.target.value = '';
        state.rankQuery = '';
        renderRankRows();
      }
    });

    // ---- 实力榜：按联赛筛选 ----
    $('#view-rank').addEventListener('change', (e) => {
      if (e.target.id !== 'rankLeague') return;
      state.rankLeague = e.target.value;
      renderRankRows();
    });

    // ---- 首页：搜索对阵 / 未来两日对阵 / 录入 ----
    $('#view-home').addEventListener('click', (e) => {
      if (e.target.closest('#hhGo')) { homeAnalyze(); return; }
      if (e.target.closest('#hhSwap')) {
        const h = $('#hhHome').value;
        $('#hhHome').value = $('#hhAway').value;
        $('#hhAway').value = h;
        return;
      }
      const btn = e.target.closest('[data-act]');
      if (!btn) return;
      const act = btn.dataset.act;
      if (act === 'boot-retry') { boot(); return; }
      if (act === 'fx-analyze') homeAnalyze(btn.dataset.h, btn.dataset.a, btn.dataset.lg || '');
      else if (act === 'fx-refetch') loadHomeFx();
      else if (act === 'fx-save') saveFxManual();
      else if (act === 'fx-del') deleteFxManual(btn.dataset.id);
      else if (act === 'fx-score-edit') fxScoreEdit(btn.dataset.id);
      else if (act === 'fx-score-save') saveFixtureScore(btn.dataset.id);
      else if (act === 'go-standings') switchTab('standings');
      else if (act === 'go-players') switchTab('players');
      else if (act === 'pl-refresh') refreshPlayers();
      else if (act === 'pl-reload') reloadPlayers();
      else if (act === 'st-refetch') { state.homeSt = null; loadHomeSt(); }
      else if (act === 'qp-copy') copyQuickPicks();
      else if (act === 'qp-goto') switchTab('analysis');
    });
    $('#view-home').addEventListener('change', (e) => {
      if (e.target.id !== 'homeStLeague') return;
      state.homeStLeague = e.target.value;
      paintHomeSt();
    });
    $('#view-home').addEventListener('keydown', (e) => {
      if (e.target.id === 'fxScH' || e.target.id === 'fxScA') {
        if (e.key === 'Enter') {
          e.preventDefault();
          const btn = $('.fx-sc-save');
          if (btn) saveFixtureScore(btn.dataset.id);
        } else if (e.key === 'Escape') {
          e.preventDefault();
          state.fxEdit = '';
          paintHomeFx();
        }
        return;
      }
      if (e.target.id !== 'hhHome' && e.target.id !== 'hhAway') return;
      if (e.key !== 'Enter') return;
      e.preventDefault();
      homeAnalyze();
    });

    // ---- 球员榜：联赛 / 榜单切换 / 立即更新 ----
    $('#view-players').addEventListener('click', (e) => {
      const btn = e.target.closest('[data-act]');
      if (!btn) return;
      const act = btn.dataset.act;
      if (act === 'pl-league') { state.playersLeague = btn.dataset.lg; paintPlayers(); }
      else if (act === 'pl-stat') { state.playersStat = btn.dataset.stat; paintPlayers(); }
      else if (act === 'pl-refresh') refreshPlayers();
      else if (act === 'pl-reload') reloadPlayers();
    });

    // ---- 联赛排名：切换联赛 / 刷新 ----
    $('#view-standings').addEventListener('change', (e) => {
      if (e.target.id !== 'stLeague') return;
      state.standingsLeague = e.target.value;
      renderStandingsView();
    });
    $('#view-standings').addEventListener('click', (e) => {
      if (e.target.closest('[data-act="st-refresh"]')) { renderStandings(); return; }
      const s = e.target.closest('[data-st-sort]');
      if (s) {
        state.stSort = s.dataset.stSort === 'ppg' ? 'ppg' : 'pts';
        renderStandingsView();
      }
    });

    // ---- 球队对比 ----
    $('#view-compare').addEventListener('click', (e) => {
      if (e.target.closest('#cmpRun')) { runCompare(); return; }
      const act = e.target.closest('[data-act]');
      if (act && act.dataset.act === 'cmp-analyze') cmpAnalyze();
    });
    $('#view-compare').addEventListener('keydown', (e) => {
      if (e.target.id !== 'cmpA' && e.target.id !== 'cmpB') return;
      if (e.key === 'Enter') { e.preventDefault(); runCompare(); }
    });

    // ---- 球队详情弹层 ----
    $('#teamModalClose').addEventListener('click', closeTeam);
    $('#teamModal').addEventListener('click', (e) => {
      if (e.target.dataset && e.target.dataset.close === '1') closeTeam();
    });
    $('#teamModalBody').addEventListener('click', (e) => {
      const rn = e.target.closest('.td-rename');
      if (rn) { startTeamRename(); return; }
      const rsave = e.target.closest('.td-rename-save');
      if (rsave) { saveTeamRename(); return; }
      const rcancel = e.target.closest('.td-rename-cancel');
      if (rcancel) { cancelTeamRename(); return; }
      const fix = e.target.closest('.td-fix-btn');
      if (fix) { setFixtureTeam(teamDetail && teamDetail.team, fix.dataset.fix); return; }
      const addBtn = e.target.closest('.td-fr-add');
      if (addBtn) { startMatchAdd(); return; }
      const addSave = e.target.closest('.td-fr.is-adding .td-me-save');
      if (addSave) { saveMatchAdd(); return; }
      const addCancel = e.target.closest('.td-fr.is-adding .td-me-cancel');
      if (addCancel) { cancelMatchAdd(); return; }
      const edit = e.target.closest('.td-fr-edit');
      if (edit) { startMatchEdit(Number(edit.dataset.edit)); return; }
      const save = e.target.closest('.td-me-save');
      if (save) { saveMatchEdit(Number(save.dataset.i)); return; }
      const cancel = e.target.closest('.td-me-cancel');
      if (cancel) { cancelMatchEdit(Number(cancel.dataset.i)); return; }
      const mg = e.target.closest('.td-merge');
      if (mg) { mergeTeams(mg.dataset.keep, mg.dataset.drop); return; }
      const ig = e.target.closest('.td-merge-ignore');
      if (ig) {
        ignoreHint(ig.dataset.a, ig.dataset.b);
        const row = ig.closest('.td-sim');
        if (row) row.remove();
      }
    });
    $('#teamModalBody').addEventListener('change', (e) => {
      const sel = e.target.closest('.td-league-sel');
      if (sel) saveTeamLeague(sel.value);
    });
    $('#teamModalBody').addEventListener('keydown', (e) => {
      const rbox = e.target.closest('.td-name.is-editing');
      if (rbox) {
        if (e.key === 'Enter') { e.preventDefault(); saveTeamRename(); }
        else if (e.key === 'Escape') { e.stopPropagation(); cancelTeamRename(); }
        return;
      }
      const abox = e.target.closest('.td-fr.is-adding');
      if (abox) {
        if (e.key === 'Enter') { e.preventDefault(); saveMatchAdd(); }
        else if (e.key === 'Escape') { e.stopPropagation(); cancelMatchAdd(); }
        return;
      }
      const box = e.target.closest('.td-fr.is-editing');
      if (!box) return;
      if (e.key === 'Enter') {
        e.preventDefault();
        saveMatchEdit(Number(box.dataset.i));
      } else if (e.key === 'Escape') {
        e.stopPropagation();       // 只结束编辑，不关弹窗
        cancelMatchEdit(Number(box.dataset.i));
      }
    });

    // ---- 相似队名提醒 ----
    $('#nameNotice').addEventListener('click', (e) => {
      if (e.target.closest('[data-mn-all]')) {
        ((state.result && state.result.meta && state.result.meta.nameHints) || [])
          .forEach((h) => { state.hintHidden[hintKey(h.a, h.b)] = 1; });
        renderNameNotice(state.result && state.result.meta);
        return;
      }
      const skip = e.target.closest('.mn-skip');
      if (skip) { ignoreHint(skip.dataset.a, skip.dataset.b); return; }
      const mg = e.target.closest('.mn-merge');
      if (mg) mergeTeams(mg.dataset.keep, mg.dataset.drop);
    });
    // ---- 任意球队名点开球队卡（hero / 历史交锋 / 球队卡内对手名）----
    document.addEventListener('click', (e) => {
      const link = e.target.closest('[data-open-team]');
      if (link && link.dataset.openTeam) openTeam(link.dataset.openTeam);
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && $('#teamModal').classList.contains('show')) closeTeam();
    });

    $('#neutralChk').addEventListener('change', (e) => {
      state.params.neutral = e.target.checked;
      schedule(80);
    });

    const slider = (id, out, key, suffix, digits) => {
      $(id).addEventListener('input', (e) => {
        const v = parseFloat(e.target.value);
        state.params[key] = v;
        try { localStorage.setItem('footdad.' + key, String(v)); } catch (err) { /* 忽略 */ }
        $(out).textContent = digits != null ? v.toFixed(digits) : v + suffix;
        schedule();
      });
    };
    slider('#halfLife', '#halfLifeOut', 'halfLife', ' 天');
    slider('#ridge', '#ridgeOut', 'ridge', '', 2);
    $('#tuneBtn').addEventListener('click', autoTune);

    $('#runBtn').addEventListener('click', () => { state.pending = false; runAnalysis(); });

    $('#view-analysis').addEventListener('input', (e) => {
      const el = e.target;
      if (el.id === 'payoutRate') {
        const v = parseFloat(el.value);
        if (isFinite(v) && v >= 10 && v <= 100) {
          state.payoutRate = v;
          try { localStorage.setItem('footdad.payoutRate', String(v)); } catch (err) { /* 忽略 */ }
          paintRefOdds();
        }
        return;
      }
      if (!el.classList || !el.classList.contains('odds-input')) return;
      state.odds[el.dataset.key] = el.value;
      paintOdds();
      if (el.dataset.key.indexOf('1x2:') === 0) renderAdvice();
    });
    $('#view-analysis').addEventListener('change', (e) => {
      const el = e.target;
      if (el.id !== 'payoutRate') return;
      let v = parseFloat(el.value);
      if (!isFinite(v)) v = 70;
      v = Math.max(10, Math.min(100, v));
      state.payoutRate = v;
      try { localStorage.setItem('footdad.payoutRate', String(v)); } catch (err) { /* 忽略 */ }
      el.value = String(v);
      paintRefOdds();
    });

    $('#view-analysis').addEventListener('click', (e) => {
      const btn = e.target.closest('[data-act]');
      if (!btn) return;
      const act = btn.dataset.act;
      if (act === 'log') openLogForm();
      else if (act === 'log-save') saveLoggedResult();
      else if (act === 'log-cancel') closeLogForm();
      else if (act === 'form-adj') autoFormAdj(btn.dataset.side);
      else if (act === 'adj-quick') quickAdjPreset(btn);
      else if (act === 'hl-short') shortenHalfLife();
      else if (act === 'rate-sync') syncPayoutRate();
      else if (act === 'intel-load') loadIntel(btn.dataset.force === '1');
      else if (act === 'intel-adj') applyIntelAdj();
      else if (act === 'intel-map-save') saveIntelMap(btn);
      else if (act === 'exp-train') trainExperts();
      else if (act === 'ai-explain') aiExplain();
      else if (act === 'reload-analysis') { state.pending = false; runAnalysis(); }
    });
    $('#view-analysis').addEventListener('keydown', (e) => {
      if (e.target.closest('.intel-map-row') && e.key === 'Enter') {
        e.preventDefault();
        const b = e.target.closest('.intel-map-row').querySelector('[data-act="intel-map-save"]');
        if (b) saveIntelMap(b);
        return;
      }
      if (!e.target.closest('.log-form')) return;
      if (e.key === 'Enter') { e.preventDefault(); saveLoggedResult(); }
      else if (e.key === 'Escape') { e.stopPropagation(); closeLogForm(); }
    });

    // ---- 联赛 tab：强度编辑 / 球队分配 ----
    $('#view-leagues').addEventListener('click', (e) => {
      if (e.target.closest('#lgAdd')) { addLeague(); return; }
      if (e.target.closest('#lgGuess')) { autoAssignLeagues(); return; }
      if (e.target.closest('#lgFit')) { fitLeagues(); return; }
      if (e.target.closest('#lgSave')) { saveLeagues(); return; }
      const del = e.target.closest('.lg-del[data-lgdel]');
      if (del) removeLeague(del.dataset.lgdel);
    });
    $('#view-leagues').addEventListener('change', (e) => {
      if (e.target.id === 'lgAuto') {
        state.leagueAuto = !!e.target.checked;
        try {
          localStorage.setItem('footdad.leagueAuto', state.leagueAuto ? '1' : '0');
        } catch (err) { /* 忽略 */ }
        schedule(80);
        return;
      }
      const sel = e.target.closest('.lg-team-sel');
      if (sel) {
        if (!state.leagues) return;
        const team = sel.dataset.team;
        if (sel.value) state.leagues.teams[team] = sel.value;
        else delete state.leagues.teams[team];
        renderLeagueTeams();
        return;
      }
      const inp = e.target.closest('.lg-input');
      if (inp) {
        if (!state.leagues) return;
        let v = parseFloat(inp.value);
        if (!isFinite(v)) v = 0.8;
        v = Math.min(2, Math.max(0.2, v));
        inp.value = v.toFixed(2);
        if (state.leagues.leagues[inp.dataset.lg] != null) {
          state.leagues.leagues[inp.dataset.lg] = v;
        }
        return;
      }
      if (e.target.id === 'lgFilter') {
        state.lgFilter = e.target.value;
        renderLeagueTeams();
      }
    });
    $('#view-leagues').addEventListener('input', (e) => {
      if (e.target.id !== 'lgSearch') return;
      state.lgQuery = e.target.value;
      renderLeagueTeams();
    });

    // ---- 数据 tab：旧备份归档 ----
    $('#view-data').addEventListener('click', (e) => {
      if (e.target.closest('#bakClean')) archiveBackups();
    });

    // ---- AI 助手：聊天 / 配置 / 工具轨迹 ----
    $('#view-ai').addEventListener('click', (e) => {
      const btn = e.target.closest('[data-act]');
      if (!btn) return;
      const act = btn.dataset.act;
      if (act === 'ai-send') submitAiInput();
      else if (act === 'ai-quick') { if (!state.ai.busy) sendAiMessage(btn.dataset.q || ''); }
      else if (act === 'ai-clear') clearAiChat();
      else if (act === 'ai-config-toggle') openAiConfig(!state.ai.configOpen);
      else if (act === 'ai-config-open') openAiConfig(true);
      else if (act === 'ai-save-config') saveAiConfigForm();
      else if (act === 'ai-test') testAiConfigForm();
      else if (act === 'ai-clear-key') clearAiKey();
      else if (act === 'ai-pick-image') { const fi = $('#aiImgInput'); if (fi) fi.click(); }
      else if (act === 'ai-img-remove') removeAiImage(btn.dataset.i);
      else if (act === 'ai-trace-toggle') {
        const idx = btn.dataset.i;
        state.ai.traceOpen[idx] = !state.ai.traceOpen[idx];
        paintAiMessages(false);
      }
    });
    $('#view-ai').addEventListener('change', (e) => {
      if (e.target.id === 'aiImgInput') {
        addAiImages(e.target.files);
        e.target.value = '';
        return;
      }
      if (e.target.id === 'aiPreset') applyAiPreset(e.target.value);
    });
    $('#view-ai').addEventListener('keydown', (e) => {
      if (e.target.id !== 'aiInput') return;
      if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        submitAiInput();
      }
    });
    $('#view-ai').addEventListener('input', (e) => {
      if (e.target.id === 'aiInput') autoGrowAiInput();
    });

    // ---- 知识库：文档管理 / 检索 ----
    $('#view-kb').addEventListener('click', (e) => {
      const btn = e.target.closest('[data-act]');
      if (!btn) return;
      const act = btn.dataset.act;
      if (act === 'kb-new') kbNew();
      else if (act === 'kb-open') kbOpen(btn.dataset.id);
      else if (act === 'kb-save') kbSave();
      else if (act === 'kb-cancel') {
        state.kb.editingId = '';
        state.kb.readonly = false;
        paintKbEditor(null);
        paintKbDocs();
      }
      else if (act === 'kb-del') kbDelete(btn.dataset.id);
      else if (act === 'kb-rebuild') kbRebuild();
      else if (act === 'kb-refresh') {
        state.kb.loaded = false;
        loadKb().then(() => { if (state.kb.loaded) toast('知识库状态已刷新'); });
      }
      else if (act === 'kb-search') kbSearch();
    });
    $('#view-kb').addEventListener('keydown', (e) => {
      if (e.target.id === 'kbSearchInput' && e.key === 'Enter' && !e.isComposing) {
        e.preventDefault();
        kbSearch();
      }
    });

    // ---- AI 能力栈：提示词模板 / 术语库 / LangChain LCEL ----
    $('#view-aistack').addEventListener('click', (e) => {
      const btn = e.target.closest('[data-act]');
      if (!btn) return;
      const act = btn.dataset.act;
      if (act === 'as-refresh') { state.aiStack.loaded = false; loadAiStack(true); }
      else if (act === 'as-prompt-cat') {
        state.aiStack.prompts.category = btn.dataset.cat || '';
        loadPrompts();
      }
      else if (act === 'as-prompt-open') selectPrompt(btn.dataset.id || '');
      else if (act === 'as-prompt-render') renderPromptPreview();
      else if (act === 'as-prompt-reset') selectPrompt(state.aiStack.prompts.activeId || '');
      else if (act === 'as-glossary-cat') {
        state.aiStack.glossary.category = btn.dataset.cat || '';
        loadGlossary();
      }
      else if (act === 'as-glossary-open') loadGlossaryDetail(btn.dataset.term || '');
      else if (act === 'as-rag-run') runLangchainRag();
    });
    $('#view-aistack').addEventListener('input', (e) => {
      const st = state.aiStack;
      if (e.target.id === 'asPromptQ') {
        st.prompts.q = e.target.value;
        if (asPromptTimer) clearTimeout(asPromptTimer);
        asPromptTimer = setTimeout(loadPrompts, 260);
        return;
      }
      if (e.target.id === 'asGlossaryQ') {
        st.glossary.q = e.target.value;
        if (asGlossaryTimer) clearTimeout(asGlossaryTimer);
        asGlossaryTimer = setTimeout(loadGlossary, 260);
        return;
      }
      if (e.target.id === 'asRagQ') { st.ragQ = e.target.value; return; }
      const varEl = e.target.closest ? e.target.closest('[data-var]') : null;
      if (varEl) st.promptVars[varEl.dataset.var] = varEl.value;
    });
    $('#view-aistack').addEventListener('keydown', (e) => {
      if (e.key !== 'Enter' || e.isComposing) return;
      if (e.target.id === 'asPromptQ') { e.preventDefault(); loadPrompts(); }
      else if (e.target.id === 'asGlossaryQ') { e.preventDefault(); loadGlossary(); }
      else if (e.target.id === 'asRagQ') { e.preventDefault(); runLangchainRag(); }
    });

    $('#tabs').addEventListener('click', (e) => {
      const btn = e.target.closest('.tab');
      if (!btn) return;
      switchTab(btn.dataset.tab);
    });

    $('#fileInput').addEventListener('change', (e) => {
      const f = e.target.files && e.target.files[0];
      if (f) uploadFile(f);
      e.target.value = '';
    });
  }

  // ---------------------------------------------------------------- 启动
  bind();
  boot();
})();

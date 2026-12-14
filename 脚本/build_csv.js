const fs = require('fs');
const dir = 'C:\\Users\\472\\Doubao\\chats\\2026-12-09\\new-chat';

// ---- CSV line splitter (handles quoted fields) ----
function splitLine(line) {
  const out = []; let cur = ''; let q = false;
  for (let i = 0; i < line.length; i++) {
    const ch = line[i];
    if (q) {
      if (ch === '"') { if (line[i + 1] === '"') { cur += '"'; i++; } else q = false; }
      else cur += ch;
    } else if (ch === '"') q = true;
    else if (ch === ',') { out.push(cur); cur = ''; }
    else cur += ch;
  }
  out.push(cur);
  return out;
}

const CN = {
  // 英超
  'Arsenal': '阿森纳', 'Aston Villa': '阿斯顿维拉', 'Bournemouth': '伯恩茅斯', 'Brentford': '布伦特福德',
  'Brighton': '布莱顿', 'Chelsea': '切尔西', 'Coventry': '考文垂', 'Crystal Palace': '水晶宫',
  'Everton': '埃弗顿', 'Fulham': '富勒姆', 'Hull': '赫尔城', 'Ipswich': '伊普斯维奇', 'Leeds': '利兹联',
  'Liverpool': '利物浦', 'Man City': '曼城', 'Man United': '曼联', 'Newcastle': '纽卡斯尔联',
  "Nott'm Forest": '诺丁汉森林', 'Sunderland': '桑德兰', 'Tottenham': '托特纳姆热刺',
  // 西甲
  'Alaves': '阿拉维斯', 'Ath Bilbao': '毕尔巴鄂竞技', 'Ath Madrid': '马德里竞技', 'Barcelona': '巴塞罗那',
  'Betis': '皇家贝蒂斯', 'Celta': '塞尔塔', 'Elche': '埃尔切', 'Espanol': '西班牙人', 'Getafe': '赫塔菲',
  'La Coruna': '拉科鲁尼亚', 'Levante': '莱万特', 'Malaga': '马拉加', 'Osasuna': '奥萨苏纳',
  'Real Madrid': '皇家马德里', 'Santander': '桑坦德竞技', 'Sevilla': '塞维利亚', 'Sociedad': '皇家社会',
  'Valencia': '瓦伦西亚', 'Vallecano': '巴列卡诺', 'Villarreal': '比利亚雷亚尔',
  // 意甲
  'Atalanta': '亚特兰大', 'Bologna': '博洛尼亚', 'Cagliari': '卡利亚里', 'Como': '科莫',
  'Fiorentina': '佛罗伦萨', 'Frosinone': '弗洛西诺内', 'Genoa': '热那亚', 'Inter': '国际米兰',
  'Juventus': '尤文图斯', 'Lazio': '拉齐奥', 'Lecce': '莱切', 'Milan': 'AC米兰', 'Monza': '蒙扎',
  'Napoli': '那不勒斯', 'Parma': '帕尔马', 'Roma': '罗马', 'Sassuolo': '萨索洛', 'Torino': '都灵',
  'Udinese': '乌迪内斯', 'Venezia': '威尼斯',
  // 德甲
  'Augsburg': '奥格斯堡', 'Bayern Munich': '拜仁慕尼黑', 'Dortmund': '多特蒙德', 'Ein Frankfurt': '法兰克福',
  'Elversberg': '埃尔弗斯贝格', 'FC Koln': '科隆', 'Freiburg': '弗赖堡', 'Hamburg': '汉堡',
  'Hoffenheim': '霍芬海姆', 'Leverkusen': '勒沃库森', "M'gladbach": '门兴格拉德巴赫', 'Mainz': '美因茨',
  'Paderborn': '帕德博恩', 'RB Leipzig': '莱比锡红牛', 'Schalke 04': '沙尔克04', 'Stuttgart': '斯图加特',
  'Union Berlin': '柏林联合', 'Werder Bremen': '云达不莱梅',
  // 法甲
  'Angers': '昂热', 'Auxerre': '欧塞尔', 'Brest': '布雷斯特', 'Le Havre': '勒阿弗尔', 'Le Mans': '勒芒',
  'Lens': '朗斯', 'Lille': '里尔', 'Lorient': '洛里昂', 'Lyon': '里昂', 'Marseille': '马赛',
  'Monaco': '摩纳哥', 'Nice': '尼斯', 'Paris FC': '巴黎FC', 'Paris SG': '巴黎圣日耳曼', 'Rennes': '雷恩',
  'Strasbourg': '斯特拉斯堡', 'Toulouse': '图卢兹', 'Troyes': '特鲁瓦',
  // 欧冠其他球队 / 不同写法
  'AEK Athens': '雅典AEK', 'Atleti': '马德里竞技', 'B. Dortmund': '多特蒙德', 'Bayern München': '拜仁慕尼黑',
  'Bodø/Glimt': '博多格林特', 'Club Brugge': '布鲁日', 'Fenerbahçe': '费内巴切', 'Feyenoord': '费耶诺德',
  'Galatasaray': '加拉塔萨雷', 'LASK': '林茨', 'Leipzig': '莱比锡红牛', 'Man Utd': '曼联',
  'PSV': '埃因霍温', 'Paris': '巴黎圣日耳曼', 'Porto': '波尔图', 'Real Betis': '皇家贝蒂斯',
  'S. Bratislava': '布拉迪斯拉发斯洛万', 'Sabah': '萨巴巴库', 'Shakhtar': '顿涅茨克矿工',
  'Slavia Praha': '布拉格斯拉维亚', 'Sporting CP': '葡萄牙体育', 'Viking': '维京'
};

const unknown = new Set();
function zh(n) {
  if (CN[n]) return CN[n];
  unknown.add(n);
  return n;
}

const rows = [];

// ---- 五大联赛 ----
const leagues = [['E0', '英超'], ['SP1', '西甲'], ['I1', '意甲'], ['D1', '德甲'], ['F1', '法甲']];
for (const [code, name] of leagues) {
  const txt = fs.readFileSync(`${dir}\\raw_${code}.csv`, 'utf8').replace(/^\uFEFF/, '');
  const lines = txt.split(/\r?\n/).filter(l => l.trim());
  const hdr = splitLine(lines[0]).map(s => s.trim());
  const iD = hdr.indexOf('Date'), iH = hdr.indexOf('HomeTeam'), iA = hdr.indexOf('AwayTeam'),
        iHG = hdr.indexOf('FTHG'), iAG = hdr.indexOf('FTAG');
  for (const line of lines.slice(1)) {
    const c = splitLine(line);
    const d = (c[iD] || '').trim(), hg = (c[iHG] || '').trim(), ag = (c[iAG] || '').trim();
    if (!d || hg === '' || ag === '') continue;          // 未开赛 / 空比分跳过
    const [dd, mm, yy] = d.split('/');
    rows.push({ date: `${yy}-${mm}-${dd}`, home: zh(c[iH].trim()), away: zh(c[iA].trim()), hg: +hg, ag: +ag, comp: name });
  }
}

// ---- 欧冠（联赛阶段正赛） ----
const ucl = JSON.parse(fs.readFileSync(`${dir}\\ucl_t.json`, 'utf8'));
for (const m of ucl) {
  if (m.status !== 'FINISHED' || m.hg === null || m.ag === null) continue;
  rows.push({ date: m.date, home: zh(m.home), away: zh(m.away), hg: m.hg, ag: m.ag, comp: '欧冠' });
}

// 排序：日期 → 赛事 → 主队
const compOrder = { '英超': 1, '西甲': 2, '意甲': 3, '德甲': 4, '法甲': 5, '欧冠': 6 };
rows.sort((a, b) => a.date.localeCompare(b.date) || compOrder[a.comp] - compOrder[b.comp] || a.home.localeCompare(b.home, 'zh'));

const esc = s => /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
const out = ['日期,主队,比分,客队,赛事'];
for (const r of rows) out.push([r.date, esc(r.home), `${r.hg}-${r.ag}`, esc(r.away), r.comp].join(','));

fs.writeFileSync(`${dir}\\2026-27赛季五大联赛及欧冠赛果.csv`, '\uFEFF' + out.join('\r\n') + '\r\n', 'utf8');

// 统计
const stat = {};
for (const r of rows) {
  stat[r.comp] = stat[r.comp] || { n: 0, min: r.date, max: r.date, teams: new Set() };
  const s = stat[r.comp];
  s.n++; if (r.date < s.min) s.min = r.date; if (r.date > s.max) s.max = r.date;
  s.teams.add(r.home); s.teams.add(r.away);
}
for (const k of Object.keys(compOrder)) {
  if (!stat[k]) { console.log(k, '无数据'); continue; }
  console.log(`${k}: 场次=${stat[k].n} 球队=${stat[k].teams.size} 起=${stat[k].min} 止=${stat[k].max}`);
}
console.log('总场次=' + rows.length);
console.log('未映射球队=' + (unknown.size ? [...unknown].join(',') : '无'));
console.log('欧冠未完成场次已跳过=' + ucl.filter(m => m.status !== 'FINISHED').length);

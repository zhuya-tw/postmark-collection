import {notificationReport, notificationReady, updateAlertState, deliverNotifications, notificationStatus} from './notifications.mjs';
import {checkSync, watchdogEnabled} from './sync-watchdog.mjs';
const PUBLIC_SITE = 'https://zhuya-tw.github.io/postmark-collection/';
const PUBLIC_ORIGIN = new URL(PUBLIC_SITE).origin;
const OWNER_ID = 353211348;
const PAGES = new Set(['temporary', 'commemorative', 'scenic', 'map', 'guide']);
const encoder = new TextEncoder();

class HttpError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

function randomHex(bytes = 32) {
  return Array.from(crypto.getRandomValues(new Uint8Array(bytes)), n => n.toString(16).padStart(2, '0')).join('');
}

async function digest(value) {
  return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(value))), n => n.toString(16).padStart(2, '0')).join('');
}

function cookie(request, name) {
  return (request.headers.get('Cookie') || '').split(';').map(part => part.trim())
    .find(part => part.startsWith(name + '='))?.slice(name.length + 1) || '';
}

function setCookie(name, value, seconds) {
  return `${name}=${value}; Path=/; Max-Age=${seconds}; HttpOnly; Secure; SameSite=Lax`;
}

function json(data, status = 200, headers = {}) {
  return Response.json(data, {status, headers: {'Cache-Control': 'private, no-store', ...headers}});
}

function redirect(path, cookies = []) {
  const headers = new Headers({Location: path, 'Cache-Control': 'no-store'});
  for (const value of cookies) headers.append('Set-Cookie', value);
  return new Response(null, {status: 302, headers});
}

async function readJson(request, limit) {
  const reader = request.body?.getReader();
  if (!reader) throw new HttpError(400, '缺少資料');
  let length = 0;
  const parts = [];
  while (true) {
    const {value, done} = await reader.read();
    if (done) break;
    length += value.byteLength;
    if (length > limit) {
      await reader.cancel();
      throw new HttpError(413, '資料過大');
    }
    parts.push(value);
  }
  const joined = new Uint8Array(length);
  let offset = 0;
  for (const part of parts) { joined.set(part, offset); offset += part.length; }
  try { return JSON.parse(new TextDecoder().decode(joined)); }
  catch { throw new HttpError(400, '資料格式錯誤'); }
}

async function session(request, env) {
  const token = cookie(request, '__Host-pm_session');
  if (!/^[a-f0-9]{64}$/.test(token)) return null;
  return env.DB.prepare('SELECT user_id FROM sessions WHERE token_hash = ? AND expires > ?')
    .bind(await digest(token), Date.now()).first();
}

async function requireOwner(request, env) {
  const current = await session(request, env);
  if (current?.user_id !== OWNER_ID) throw new HttpError(401, '請先以管理者帳號登入');
}

async function validReportToken(request, env) {
  const token = request.headers.get('Authorization')?.match(/^Bearer ([a-f0-9]{64})$/)?.[1];
  if (!token || !/^[a-f0-9]{64}$/.test(env.REPORT_TOKEN || '')) return false;
  const a = await digest(token), b = await digest(env.REPORT_TOKEN);
  let difference = 0;
  for (let i = 0; i < a.length; i++) difference |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return difference === 0;
}

async function login(request, env) {
  if (!env.GITHUB_CLIENT_ID || !env.GITHUB_CLIENT_SECRET) throw new HttpError(503, '登入設定尚未完成');
  const state = randomHex(), verifier = randomHex();
  const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', encoder.encode(verifier)));
  const challenge = btoa(String.fromCharCode(...hash)).replaceAll('+', '-').replaceAll('/', '_').replaceAll('=', '');
  await env.DB.batch([
    env.DB.prepare('DELETE FROM login_flows WHERE expires < ?').bind(Date.now()),
    env.DB.prepare('INSERT INTO login_flows VALUES (?, ?, ?)').bind(await digest(state), verifier, Date.now() + 600000)
  ]);
  const target = new URL('https://github.com/login/oauth/authorize');
  for (const [key, value] of Object.entries({client_id: env.GITHUB_CLIENT_ID,
    redirect_uri: new URL('/auth/callback', request.url).href, state,
    code_challenge: challenge, code_challenge_method: 'S256', scope: '', login: 'zhuya-tw'})) {
    target.searchParams.set(key, value);
  }
  return redirect(target.href, [setCookie('__Host-pm_flow', state, 600)]);
}

async function callback(request, env) {
  const url = new URL(request.url), state = url.searchParams.get('state');
  const code = url.searchParams.get('code');
  if (!state || !/^[a-f0-9]{64}$/.test(state) || cookie(request, '__Host-pm_flow') !== state || !code || code.length > 512) {
    throw new HttpError(400, '登入驗證已失效，請重新登入');
  }
  const flow = await env.DB.prepare('DELETE FROM login_flows WHERE state_hash = ? RETURNING verifier, expires')
    .bind(await digest(state)).first();
  if (!flow || flow.expires <= Date.now()) throw new HttpError(400, '登入驗證已失效，請重新登入');
  const response = await fetch('https://github.com/login/oauth/access_token', {
    method: 'POST', headers: {Accept: 'application/json', 'Content-Type': 'application/json'},
    body: JSON.stringify({client_id: env.GITHUB_CLIENT_ID, client_secret: env.GITHUB_CLIENT_SECRET,
      code, code_verifier: flow.verifier, redirect_uri: new URL('/auth/callback', request.url).href}),
    signal: AbortSignal.timeout(10000)
  });
  const access = await response.json();
  if (!response.ok || !access.access_token) throw new HttpError(401, 'GitHub 登入未完成，請重新登入');
  const userResponse = await fetch('https://api.github.com/user', {
    headers: {Authorization: 'Bearer ' + access.access_token, Accept: 'application/vnd.github+json', 'User-Agent': 'Postmark-Admin'},
    signal: AbortSignal.timeout(10000)
  });
  const user = await userResponse.json();
  if (!userResponse.ok || user.id !== OWNER_ID) throw new HttpError(403, '目前登入帳號沒有管理權限');
  const token = randomHex();
  await env.DB.batch([
    env.DB.prepare('DELETE FROM sessions WHERE expires < ?').bind(Date.now()),
    env.DB.prepare('INSERT INTO sessions VALUES (?, ?, ?)').bind(await digest(token), OWNER_ID, Date.now() + 8 * 3600000)
  ]);
  return redirect('/admin', [setCookie('__Host-pm_session', token, 28800), setCookie('__Host-pm_flow', '', 0)]);
}

async function recordView(request, env) {
  if (request.headers.get('Origin') !== PUBLIC_ORIGIN) throw new HttpError(403, '不允許的來源');
  if (request.headers.get('Content-Type')?.split(';')[0] !== 'application/json') throw new HttpError(415, '資料格式錯誤');
  const event = await readJson(request, 1024);
  if (!/^[a-f0-9]{32}$/.test(event.id || '') || !/^[a-f0-9]{32}$/.test(event.visitor || '') || !PAGES.has(event.page)) {
    throw new HttpError(400, '資料格式錯誤');
  }
  const parts = new Intl.DateTimeFormat('en-CA', {timeZone: 'Asia/Taipei', year: 'numeric', month: '2-digit', day: '2-digit'}).formatToParts();
  const values = Object.fromEntries(parts.map(part => [part.type, part.value]));
  const day = `${values.year}-${values.month}-${values.day}`;
  const key = await crypto.subtle.importKey('raw', encoder.encode(env.VISITOR_SALT), {name: 'HMAC', hash: 'SHA-256'}, false, ['sign']);
  const signed = await crypto.subtle.sign('HMAC', key, encoder.encode(day + '/' + event.visitor));
  const visitorHash = Array.from(new Uint8Array(signed), n => n.toString(16).padStart(2, '0')).join('');
  const recent = await env.DB.prepare('SELECT COUNT(*) AS n FROM pageviews WHERE visitor_hash = ? AND created > ?')
    .bind(visitorHash, Date.now() - 60000).first();
  if (recent.n >= 30) throw new HttpError(429, '請稍後再試');
  await env.DB.prepare('INSERT OR IGNORE INTO pageviews VALUES (?, ?, ?, ?, ?)')
    .bind(event.id, day, event.page, visitorHash, Date.now()).run();
  return new Response(null, {status: 204, headers: {'Access-Control-Allow-Origin': PUBLIC_ORIGIN, Vary: 'Origin'}});
}

async function saveReport(request, env) {
  if (!await validReportToken(request, env)) throw new HttpError(401, '未授權');
  const value = await readJson(request, 100000);
  if (!value.health || !Number.isFinite(Date.parse(value.health.checked_at)) || !Array.isArray(value.health.issues)
    || !value.health.sources || !value.counts || !['ok', 'attention', 'retained'].includes(value.health.status)) {
    throw new HttpError(400, '檢查報告格式錯誤');
  }
  for (const name of ['stamps', 'commemorative', 'scenic']) {
    if (!Number.isSafeInteger(value.counts[name]) || value.counts[name] < 0) throw new HttpError(400, '筆數格式錯誤');
  }
  const time = new Date(value.health.checked_at).toISOString();
  await env.DB.prepare('INSERT INTO reports VALUES (1, ?, ?) ON CONFLICT(id) DO UPDATE SET checked_at=excluded.checked_at, payload=excluded.payload WHERE excluded.checked_at >= reports.checked_at')
    .bind(time, JSON.stringify(value)).run();
  await ensureSourceHistory(env);
  const checks = (value.health.source_checks || []).filter(check => check.failures?.length || check.status === 'conflict');
  if (checks.length) {
    const id = [value.run_id || '', value.run_attempt || 1, time].join('/');
    await env.DB.prepare('INSERT OR IGNORE INTO source_check_history VALUES (?, ?, ?)')
      .bind(id, time, JSON.stringify({run_id:value.run_id, checks})).run();
  }
  await env.DB.prepare('DELETE FROM source_check_history WHERE checked_at < ?')
    .bind(new Date(Date.now() - 30 * 86400000).toISOString()).run();
  return json({saved: true});
}

async function ensureSourceHistory(env) {
  await env.DB.prepare('CREATE TABLE IF NOT EXISTS source_check_history (id TEXT PRIMARY KEY, checked_at TEXT NOT NULL, payload TEXT NOT NULL)').run();
}

async function dashboardData(env) {
  await ensureSourceHistory(env);
  const start = new Date(Date.now() - 6 * 86400000);
  const parts = new Intl.DateTimeFormat('en-CA', {timeZone: 'Asia/Taipei', year: 'numeric', month: '2-digit', day: '2-digit'}).formatToParts(start);
  const values = Object.fromEntries(parts.map(part => [part.type, part.value]));
  const firstDay = `${values.year}-${values.month}-${values.day}`;
  const results = await env.DB.batch([
    env.DB.prepare('SELECT day, COUNT(*) AS views, COUNT(DISTINCT visitor_hash) AS visitors FROM pageviews WHERE day >= ? GROUP BY day ORDER BY day DESC').bind(firstDay),
    env.DB.prepare('SELECT payload FROM reports WHERE id=1'),
    env.DB.prepare('SELECT checked_at,payload FROM source_check_history ORDER BY checked_at DESC LIMIT 10')
  ]);
  return {days: results[0].results, report: results[1].results[0] ? JSON.parse(results[1].results[0].payload) : null,
    source_history:results[2].results.map(row => ({checked_at:row.checked_at, ...JSON.parse(row.payload)})),
    notifications:await notificationStatus(env)};
}

function adminPage() {
  const nonce = randomHex(16);
  const html = `<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>郵戳慢慢集｜管理</title>
<style>body{margin:0;background:#f9f6ef;color:#233c4d;font:16px/1.7 "Microsoft JhengHei",sans-serif}header{background:#233c4d;color:white;padding:24px}main{max-width:1000px;margin:auto;padding:24px}a{color:#277086}button{font:inherit;padding:8px 16px;cursor:pointer}.tiles{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}.tile,section{padding:20px;border:1px solid #e6dfd1;background:white;border-radius:12px;margin-bottom:20px}.tile strong{display:block;font-size:28px}table{width:100%;border-collapse:collapse}td,th{padding:8px;text-align:left;border-bottom:1px solid #ddd}.scroll{overflow-x:auto}#issues p{margin:8px 0}nav{display:flex;justify-content:space-between;gap:12px}@media(max-width:600px){main{padding:16px}.tiles{grid-template-columns:1fr}.tile{margin:0}table{font-size:14px}}</style>
<header><h1>郵戳慢慢集｜管理</h1></header><main><nav><a href="${PUBLIC_SITE}">返回郵戳網站</a><button id="logout">登出</button></nav><p id="status" role="status">正在讀取管理資訊…</p><div class="tiles" id="tiles"></div><section><h2>最近 7 天流量</h2><p>匿名訪客依瀏覽器識別計算，同一人在不同裝置會分開計數。數字從本功能啟用後累計。</p><div class="scroll"><table><thead><tr><th>日期（台灣）</th><th>瀏覽次數</th><th>匿名訪客</th></tr></thead><tbody id="traffic"></tbody></table></div></section><section><h2>Email 通知</h2><p id="email-state">正在讀取通知狀態…</p><button id="email-test" disabled>測試異常與恢復通知</button></section><section><h2>資料檢查</h2><p id="checked"></p><div id="counts"></div><div id="sources"></div><div id="issues"></div></section><section><h2>網站維護說明</h2><p>自動更新只在網站託管平台的排程成功執行時生效。未取得確認的郵寄地址不會自行推測為「901 支局」。</p></section><section><h2>索戳指南參考資料</h2><p>本指南為操作整理，實際辦理依中華郵政與各承辦局公告。</p><ul><li><a href="https://www.post.gov.tw/post/internet/Customer_service/index.jsp?ID=16020601&defaultAllOpen=1&sn=0ECA278C-7350-4CA8-BFE2-5EEC6838631F" target="_blank" rel="noopener noreferrer">官方索戳流程說明 ↗</a></li><li><a href="https://www.post.gov.tw/post/internet/Customer_service/index.jsp?ID=160202&amp;control_type=result&amp;question_sn=A96014A7-5A4D-455F-8E07-C1A5BA130F30" target="_blank" rel="noopener noreferrer">官方補蓋期限問答 ↗</a></li><li><a href="https://www.post.gov.tw/post/internet/Customer_service/index.jsp?ID=16020601&amp;defaultAllOpen=1&amp;sn=53A348BB-C2E2-4503-9B20-29EC03AB595B" target="_blank" rel="noopener noreferrer">官方甲戳／癸戳與回郵說明 ↗</a></li><li><a href="https://www.post.gov.tw/post/internet/Message/index.jsp?ID=150105&amp;control_type=page&amp;news_cat=6&amp;news_no=74964&amp;news_type=latest_news" target="_blank" rel="noopener noreferrer">官方臨局實寄戳與癸字戳介紹 ↗</a></li><li><a href="https://www.post.gov.tw/post/internet/Law/index.jsp?ID=170302&amp;ch_class_id=782" target="_blank" rel="noopener noreferrer">集郵業務營業規章 ↗</a></li><li><a href="https://www.post.gov.tw/post/download/郵件資費小冊_11503版.pdf" target="_blank" rel="noopener noreferrer">中華郵政郵件資費小冊 ↗</a></li></ul></section></main>
<script nonce="${nonce}">
const node=(tag,text)=>{const n=document.createElement(tag);n.textContent=text;return n};
function renderSourceChecks(health,history){
const section=node('section','');section.append(node('h2','官方來源核對紀錄'));
const labels={'timeout':'連線或讀取逾時','connection-error':'連線中斷','tls-error':'憑證驗證失敗','http-error':'HTTP 錯誤','content-mismatch':'核對文字未出現','record-mismatch':'局所與地址未在同一筆紀錄','address-conflict':'官方地址資料衝突','parse-or-validation-error':'內容解析或格式核對失敗','retry-budget-exhausted':'本次核對已達時間上限'};
const states={verified:'已核對成功',failed:'來源仍待重查',conflict:'地址衝突，待管理者核對'};
const records=[{checked_at:health.checked_at,checks:health.source_checks||[]},...(history||[]).filter(x=>x.checked_at!==new Date(health.checked_at).toISOString())];
for(const record of records){if(!record.checks.length)continue;const details=node('details','');details.append(node('summary',new Date(record.checked_at).toLocaleString('zh-TW',{timeZone:'Asia/Taipei'})));
for(const check of record.checks){details.append(node('p',check.name+' · '+(states[check.status]||'待核對')));
for(const failure of check.failures||[]){details.append(node('p',failure.url+' · '+(labels[failure.kind]||'核對失敗')+(failure.http_status?' '+failure.http_status:'')+(failure.error_type?'（'+failure.error_type+'）':'')+' · 第 '+failure.attempt+' 次'));}}
section.append(details);}
if(section.children.length>1)document.getElementById('issues').parentElement.after(section);
}
function setupEmail(n){const state=document.getElementById('email-state'),button=document.getElementById('email-test');state.textContent=n?.configured?'已啟用異常去重與恢復通知。待寄 '+n.pending+' 封。':'獨立 email 通知尚未啟用。';button.disabled=!n?.configured;button.onclick=async()=>{button.disabled=true;try{const r=await fetch('/api/notification-test',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({id:crypto.randomUUID().replaceAll('-','')})});if(!r.ok)throw Error();state.textContent='異常與恢復測試信已交由寄信服務處理，請確認收件匣。'}catch{state.textContent='測試信尚未寄送成功，請檢查寄信設定。'}finally{button.disabled=false}}}
document.getElementById('logout').onclick=async()=>{await fetch('/auth/logout',{method:'POST'});location.href='${PUBLIC_SITE}'};
(async()=>{try{const r=await fetch('/api/dashboard',{cache:'no-store'});if(r.status===401){location.href='/auth/login';return}if(!r.ok)throw Error();const d=await r.json();setupEmail(d.notifications);document.getElementById('status').textContent='已以 zhuya-tw 登入';
const today=new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Taipei',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());const current=d.days.find(x=>x.day===today)||{views:0,visitors:0};
for(const [title,value] of [['今日瀏覽次數',current.views],['今日匿名訪客',current.visitors],['近 7 天瀏覽次數',d.days.reduce((a,x)=>a+x.views,0)]]){const tile=node('div',title);tile.className='tile';tile.append(node('strong',String(value)));document.getElementById('tiles').append(tile)}
for(const x of d.days){const row=node('tr','');row.append(node('td',x.day),node('td',x.views),node('td',x.visitors));document.getElementById('traffic').append(row)}
if(!d.report){document.getElementById('checked').textContent='尚未收到自動更新報告。';return}
const h=d.report.health;document.getElementById('checked').textContent='最近檢查 '+new Date(h.checked_at).toLocaleString('zh-TW',{timeZone:'Asia/Taipei'});
renderSourceChecks(h,d.source_history);
document.getElementById('counts').textContent='臨時郵局 '+d.report.counts.stamps+' 筆 · 紀念戳 '+d.report.counts.commemorative+' 筆 · 風景戳 '+d.report.counts.scenic+' 筆';
const sourceNames={stamps:'臨時郵局戳',commemorative:'紀念戳',scenic:'風景戳',offices:'索戳局所地址',map_offices:'地圖：郵局',map_mailboxes:'地圖：郵筒',map_lockers:'地圖：i郵箱'};
for(const [name,x] of Object.entries(h.sources)){document.getElementById('sources').append(node('p',(sourceNames[name]||name)+'：'+(x.status==='ok'?'同步成功':'保留上次資料')+'，嘗試 '+x.attempts+' 次'))}
const kinds={'unresolved-mailing-recipient':'收件單位與地址尚未由官方來源唯一對應','mailing-format-unrecognized':'公告收件格式無法解析，需核對原文','mailing-field-contamination':'收件欄位混入地址或其他公告內容','missing-postcode':'公告地址缺少可核對的郵遞區號','postcode-conflict':'公告郵遞區號與官方資料不一致','ambiguous-postcode':'地址對到多個郵遞區號，需核對','missing-image':'缺少戳圖','missing-mailing-information':'收件資訊待核對','recipient-contains-address':'收件人與地址待拆分','missing-office-address':'設置局所地址待核對','unverified-placement-list':'設置名單待核對','office-source-recheck':'地址來源需要重查','missing-activity-location':'活動座標尚待核對','ambiguous-activity-location':'活動場地對到多個位置','activity-location-source-recheck':'活動座標來源需要重查'};
kinds['office-source-conflict']='官方地址資料出現衝突';
for(const x of h.issues){document.getElementById('issues').append(node('p',x.title+' · '+(kinds[x.kind]||'資料待核對')))}
if(!h.issues.length)document.getElementById('issues').textContent='本次資料檢查通過。';
}catch{document.getElementById('status').textContent='管理資訊暫時無法讀取，請重新整理。'}})();
</script></html>`;
  return new Response(html, {headers: {'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'private, no-store',
    'Content-Security-Policy': `default-src 'none'; script-src 'nonce-${nonce}'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'`,
    'Referrer-Policy': 'no-referrer', 'X-Content-Type-Options': 'nosniff'}});
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url), path = url.pathname;
    try {
      if (!env.DB) throw new HttpError(503, '管理服務設定中');
      if (path === '/auth/login' && request.method === 'GET') return await login(request, env);
      if (path === '/auth/callback' && request.method === 'GET') return await callback(request, env);
      if (path === '/api/view' && request.method === 'OPTIONS') {
        if (request.headers.get('Origin') !== PUBLIC_ORIGIN) throw new HttpError(403, '不允許的來源');
        return new Response(null, {status: 204, headers: {'Access-Control-Allow-Origin': PUBLIC_ORIGIN,
          'Access-Control-Allow-Methods': 'POST', 'Access-Control-Allow-Headers': 'Content-Type', Vary: 'Origin', 'Access-Control-Max-Age': '3600'}});
      }
      if (path === '/api/view' && request.method === 'POST') {
        if (!env.VISITOR_SALT) throw new HttpError(503, '統計設定中');
        return await recordView(request, env);
      }
      if (path === '/api/report' && request.method === 'POST') return await saveReport(request, env);
      if (path === '/api/notification-report' && request.method === 'POST') {
        if (!await validReportToken(request, env)) throw new HttpError(401, '未授權');
        if (watchdogEnabled(env)) return json({enabled:true, deferred:true});
        return json(await notificationReport(await readJson(request, 2048), env));
      }
      if (path === '/api/notification-test' && request.method === 'POST') {
        await requireOwner(request, env);
        if (request.headers.get('Origin') !== url.origin) throw new HttpError(403, '不允許的來源');
        if (!notificationReady(env)) throw new HttpError(503, '獨立 email 通知設定尚未完成');
        const value = await readJson(request, 128);
        if (!/^[a-f0-9]{32}$/.test(value.id || '')) throw new HttpError(400, '測試編號格式錯誤');
        const stream = 'test/'+value.id;
        await updateAlertState(env, stream, 1, [{key:'test',text:'模擬收件資料異常'}], PUBLIC_SITE, true);
        const first = await deliverNotifications(env, stream);
        await updateAlertState(env, stream, 2, [{key:'test',text:'模擬收件資料異常'}], PUBLIC_SITE, true);
        const duplicate = await deliverNotifications(env, stream);
        await updateAlertState(env, stream, 3, [], PUBLIC_SITE, true);
        const second = await deliverNotifications(env, stream);
        return json({tested:true,sent:first+duplicate+second,alert_sent:first,duplicate_sent:duplicate,recovery_sent:second});
      }
      if (path === '/' || path === '/admin' || path === '/api/dashboard' || path === '/auth/logout') {
        await requireOwner(request, env);
        if (path === '/auth/logout' && request.method === 'POST') {
          if (request.headers.get('Origin') !== url.origin) throw new HttpError(403, '不允許的來源');
          await env.DB.prepare('DELETE FROM sessions WHERE token_hash = ?').bind(await digest(cookie(request, '__Host-pm_session'))).run();
          return json({loggedOut: true}, 200, {'Set-Cookie': setCookie('__Host-pm_session', '', 0)});
        }
        if (request.method !== 'GET') throw new HttpError(405, '不支援的方法');
        if (path === '/api/dashboard') return json(await dashboardData(env));
        if (path === '/' || path === '/admin') return adminPage();
      }
      throw new HttpError(404, '找不到頁面');
    } catch (error) {
      if (error.status === 401 && (path === '/admin' || path === '/') && request.method === 'GET') return redirect('/auth/login');
      return json({error: error instanceof HttpError ? error.message : '服務暫時無法使用'}, error.status || 503);
    }
  },
  async scheduled(event, env) {
    if (event.cron === '7,22,37,52 * * * *') {
      await checkSync(env);
      return;
    }
    if (notificationReady(env)) await deliverNotifications(env);
    await env.DB.batch([
      env.DB.prepare('DELETE FROM sessions WHERE expires < ?').bind(Date.now()),
      env.DB.prepare('DELETE FROM login_flows WHERE expires < ?').bind(Date.now()),
      env.DB.prepare('DELETE FROM pageviews WHERE created < ?').bind(Date.now() - 90 * 86400000)
    ]);
  }
};

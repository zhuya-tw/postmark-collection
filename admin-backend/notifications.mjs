const CRITICAL = new Set(['mailing-format-unrecognized','mailing-field-contamination',
  'recipient-contains-address','postcode-conflict','ambiguous-postcode','unresolved-mailing-recipient',
  'missing-mailing-information','missing-postcode','missing-activity-location',
  'ambiguous-activity-location','activity-location-source-recheck','office-source-recheck','office-source-conflict','missing-office-address']);
const ADMIN = 'https://postmark-admin.joas0123.workers.dev/admin';
const LABELS = {'mailing-format-unrecognized':'公告收件格式無法解析','mailing-field-contamination':'收件欄位內容混用',
  'recipient-contains-address':'收件人與地址未拆分','postcode-conflict':'郵遞區號與官方資料不一致',
  'ambiguous-postcode':'地址對到多個郵遞區號','unresolved-mailing-recipient':'收件單位與地址無法唯一對應',
  'missing-mailing-information':'收件資訊缺漏','missing-postcode':'郵遞區號尚未查證',
  'missing-activity-location':'活動座標尚待核對','ambiguous-activity-location':'活動場地對到多個位置',
  'activity-location-source-recheck':'活動座標查詢來源暫時失敗','office-source-recheck':'官方局所地址來源需要核對',
  'missing-office-address':'設置局所地址缺漏','office-source-conflict':'官方地址資料出現衝突'};
const changes = result => Number(result.meta?.changes ?? result.changes ?? 0);

export async function ensureNotifications(env) {
  await env.DB.batch([
    env.DB.prepare('CREATE TABLE IF NOT EXISTS alert_state (stream TEXT PRIMARY KEY, version INTEGER NOT NULL, cursor INTEGER NOT NULL, active TEXT NOT NULL)'),
    env.DB.prepare('CREATE TABLE IF NOT EXISTS alert_outbox (id TEXT PRIMARY KEY, stream TEXT NOT NULL, cursor INTEGER NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL, created INTEGER NOT NULL, lease INTEGER NOT NULL DEFAULT 0, sent INTEGER, provider_id TEXT)')
  ]);
}

export function alertItems(health, conclusion) {
  const items = [];
  for (const issue of health?.issues || []) {
    if (CRITICAL.has(issue.kind)) items.push({key:[issue.source,issue.id,issue.kind].join('/'),
      text:`${String(issue.title || '收件資料').slice(0,160)}：${LABELS[issue.kind] || '收件資料需要核對'}`});
  }
  for (const [name, source] of Object.entries(health?.sources || {})) {
    if (source.status === 'retained') items.push({key:'source/'+name, text:name+' 同步失敗，保留上一份資料'});
  }
  if (conclusion !== 'success' && !items.length) items.push({key:'workflow/failure', text:'網站同步、檢查或部署流程未成功，請查看工作流程紀錄。'});
  return [...new Map(items.map(item => [item.key,item])).values()].sort((a,b)=>a.key.localeCompare(b.key));
}

async function id(value) {
  return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(value))),
    byte=>byte.toString(16).padStart(2,'0')).join('');
}

export async function updateAlertState(env, stream, order, items, runUrl, test=false) {
  await ensureNotifications(env);
  await env.DB.prepare('INSERT OR IGNORE INTO alert_state VALUES (?,0,0,?)').bind(stream,'[]').run();
  for (let attempt=0; attempt<4; attempt++) {
    const old = await env.DB.prepare('SELECT * FROM alert_state WHERE stream=?').bind(stream).first();
    if (old.cursor >= order) return;
    const previous = JSON.parse(old.active), previousKeys = new Set(previous.map(item=>item.key));
    const added = items.filter(item=>!previousKeys.has(item.key));
    const recovered = !items.length && previous.length > 0;
    const subject = `${test?'【通知測試】':''}郵戳慢慢集｜${recovered?'已恢復正常':'發現異常'}`;
    const body = (recovered ? '先前通知的異常已全部解除，系統已恢復正常。\n' :
      '系統發現新的異常，會繼續依排程重查。相同異常不會每次重複寄信。\n')+
      (recovered?previous:added).map(item=>'• '+item.text).join('\n')+
      `\n\n管理區：${ADMIN}\n工作流程：${runUrl}\n`+
      (test?'\n這是通知測試，正式網站與資料不受影響。':'');
    const statements = [env.DB.prepare('UPDATE alert_state SET version=version+1,cursor=?,active=? WHERE stream=? AND version=? AND cursor<?')
      .bind(order,JSON.stringify(items),stream,old.version,order)];
    if (added.length || recovered) {
      const eventId = await id(`${stream}/${order}/${recovered?'recovery':'alert'}`);
      statements.push(env.DB.prepare('INSERT OR IGNORE INTO alert_outbox (id,stream,cursor,subject,body,created) SELECT ?,?,?,?,?,? WHERE EXISTS (SELECT 1 FROM alert_state WHERE stream=? AND version=? AND cursor=?)')
        .bind(eventId,stream,order,subject,body,Date.now(),stream,old.version+1,order));
    }
    const result = await env.DB.batch(statements);
    if (changes(result[0]) === 1) return;
  }
  throw new Error('通知狀態寫入衝突，請重試');
}

export function notificationReady(env) {
  return env.ALERTS_ENABLED === 'true' && !!env.RESEND_API_KEY &&
    /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(env.ALERT_EMAIL_TO || '');
}

export async function deliverNotifications(env, stream='production') {
  if (!notificationReady(env)) throw new Error('寄信設定未完成');
  await ensureNotifications(env);
  const pending = await env.DB.prepare('SELECT * FROM alert_outbox WHERE sent IS NULL AND stream=? ORDER BY created,cursor LIMIT 10').bind(stream).all();
  let sent = 0;
  for (const event of pending.results) {
    // Never blindly retry outside the provider's 24-hour idempotency window.
    if (Date.now()-event.created > 23*3600000) throw new Error('待寄信件超過安全重試期限，需管理者核對寄送紀錄');
    const leased = await env.DB.prepare('UPDATE alert_outbox SET lease=? WHERE id=? AND sent IS NULL AND lease<?')
      .bind(Date.now()+60000,event.id,Date.now()).run();
    if (!changes(leased)) break;
    try {
      const response = await fetch('https://api.resend.com/emails', {method:'POST',headers:{
        Authorization:'Bearer '+env.RESEND_API_KEY,'Content-Type':'application/json','Idempotency-Key':'postmark/'+event.id},
        body:JSON.stringify({from:env.ALERT_EMAIL_FROM || '郵戳慢慢集 <onboarding@resend.dev>',to:[env.ALERT_EMAIL_TO],subject:event.subject,text:event.body}),
        signal:AbortSignal.timeout(15000)});
      const result = await response.json();
      if (!response.ok || typeof result.id !== 'string') throw new Error('寄信服務未接受信件');
      await env.DB.prepare('UPDATE alert_outbox SET sent=?,provider_id=?,lease=0 WHERE id=?').bind(Date.now(),result.id,event.id).run();
      sent++;
    } catch (error) {
      await env.DB.prepare('UPDATE alert_outbox SET lease=0 WHERE id=?').bind(event.id).run();
      throw new Error('通知寄送未完成，稍後會使用相同識別碼重試');
    }
  }
  return sent;
}

export async function notificationStatus(env) {
  await ensureNotifications(env);
  const counts = await env.DB.prepare('SELECT COUNT(*) AS pending FROM alert_outbox WHERE stream IN (?,?) AND sent IS NULL').bind('production','sync-watchdog').first();
  const last = await env.DB.prepare('SELECT MAX(sent) AS sent FROM alert_outbox WHERE stream IN (?,?)').bind('production','sync-watchdog').first();
  return {enabled:env.ALERTS_ENABLED==='true',configured:notificationReady(env),pending:counts.pending,last_sent:last.sent};
}

export async function notificationReport(value, env) {
  if (env.ALERTS_ENABLED !== 'true') return {enabled:false};
  if (!notificationReady(env)) throw new Error('寄信設定未完成');
  const run = value.run;
  if (!run || !Number.isSafeInteger(run.number) || run.number<1 || run.number>1e9 ||
      !Number.isSafeInteger(run.attempt) || run.attempt<1 || run.attempt>999 || !/^\d+$/.test(String(run.id)) ||
      !['success','failure','cancelled','timed_out','action_required','startup_failure','stale','skipped','neutral'].includes(run.conclusion)) throw new Error('工作流程通知格式不符');
  const latest = await env.DB.prepare('SELECT payload FROM reports WHERE id=1').first();
  const report = latest ? JSON.parse(latest.payload) : null;
  if (Number.isSafeInteger(report?.run_number) && report.run_number*1000+(report.run_attempt||1) > run.number*1000+run.attempt) {
    return {enabled:true,ignored:true};
  }
  const health = String(report?.run_id) === String(run.id) ? report.health : null;
  const issues = alertItems(health,run.conclusion);
  if (run.conclusion === 'success' && !health) throw new Error('缺少本次檢查報告，不能宣告恢復正常');
  await updateAlertState(env,'production',run.number*1000+run.attempt,issues,
    'https://github.com/zhuya-tw/postmark-collection/actions/runs/'+run.id);
  const sent = await deliverNotifications(env);
  return {enabled:true,sent};
}

import test from 'node:test';
import assert from 'node:assert/strict';
import {DatabaseSync} from 'node:sqlite';
import {ensureNotifications,updateAlertState,deliverNotifications,notificationReport,alertItems} from './notifications.mjs';
import {checkSync} from './sync-watchdog.mjs';

function environment() {
  const sqlite = new DatabaseSync(':memory:');
  sqlite.exec('CREATE TABLE reports(id INTEGER PRIMARY KEY,checked_at TEXT,payload TEXT)');
  const DB = {prepare(sql) {
    let values=[];
    return {bind(...args){values=args;return this;},
      async first(){return sqlite.prepare(sql).get(...values)||null;},
      async all(){return {results:sqlite.prepare(sql).all(...values)};},
      async run(){return {meta:sqlite.prepare(sql).run(...values)};},
      execute(){return {meta:sqlite.prepare(sql).run(...values)};}};
  },async batch(statements){sqlite.exec('BEGIN');try{const r=statements.map(x=>x.execute());sqlite.exec('COMMIT');return r;}catch(e){sqlite.exec('ROLLBACK');throw e;}}};
  return {sqlite,DB,ALERTS_ENABLED:'true',RESEND_API_KEY:'test-only',ALERT_EMAIL_TO:'owner@example.test'};
}
const issue=(key='a')=>({key,text:'異常 '+key});

test('watchdog dispatches once and sends a single failure notice followed by recovery', async () => {
  const env = {...environment(), SYNC_DISPATCH_TOKEN:'test-dispatch'};
  const original = globalThis.fetch;
  const now = Date.parse('2026-12-17T10:07:00Z');
  let runs = [], dispatches = [], mails = [];
  globalThis.fetch = async (url, options) => {
    if (url.endsWith('/dispatches')) {
      dispatches.push(JSON.parse(options.body));
      return new Response(null,{status:204});
    }
    if (url.includes('/runs?')) return Response.json({workflow_runs:runs});
    if (url.endsWith('/runs/12/attempts/1/jobs')) {
      return Response.json({jobs:[{name:'check-scheduled-slot',steps:[
        {name:'同一時段已由備援發布',conclusion:'success'}
      ]}]});
    }
    assert.equal(url,'https://api.resend.com/emails');
    mails.push(JSON.parse(options.body));
    return Response.json({id:'mail-'+mails.length});
  };
  try {
    await Promise.all([checkSync(env,now),checkSync(env,now)]);
    assert.equal(dispatches.length,1);
    assert.equal(dispatches[0].ref,'main');
    assert.equal(mails.length,0);
    runs = [{id:10, run_number:1, run_attempt:1, status:'completed', conclusion:'failure',
             display_title:'補跑郵戳同步 '+dispatches[0].inputs.watchdog_id}];
    await checkSync(env,now+1);
    await checkSync(env,now+2);
    assert.equal(dispatches.length,1);
    assert.equal(mails.length,1);
    assert.match(mails[0].subject,/發現異常/);
    runs.unshift({...runs[0],id:11,run_number:2,conclusion:'success',display_title:'定期同步郵戳並檢查資料'});
    env.sqlite.prepare('INSERT INTO reports VALUES (1,?,?)').run(new Date(now).toISOString(),JSON.stringify({
      run_id:'11',run_attempt:1,health:{checked_at:new Date(now).toISOString(),issues:[]}
    }));
    await checkSync(env,now+3);
    assert.equal(mails.length,2);
    assert.match(mails[1].subject,/已恢復正常/);
    assert.equal(env.sqlite.prepare('SELECT count(*) count FROM sync_retry').get().count,0);
    runs.unshift({...runs[0],id:12,run_number:3,event:'schedule'});
    await checkSync(env,now+4);
    assert.equal(dispatches.length,1);
    assert.equal(mails.length,2);
    await checkSync(env,now+4*60*60_000);
    assert.equal(dispatches.length,2);
    assert.equal(mails.length,2);
  } finally {
    globalThis.fetch = original;
    env.sqlite.close();
  }
});
test('venue review and coordinate source failures participate in incident notifications',()=>{
  for(const kind of ['missing-activity-location','ambiguous-activity-location','activity-location-source-recheck',
    'office-source-recheck','office-source-conflict','missing-office-address']) {
    const items=alertItems({issues:[{source:'stamps',id:'post-1',title:'活動',kind}]},'success');
    assert.equal(items.length,1);assert.match(items[0].text,/活動/);
  }
});
const update=(env,order,items)=>updateAlertState(env,'production',order,items,'https://github.com/zhuya-tw/postmark-collection/actions/runs/1');

async function usingMail(callback) {
  const original=globalThis.fetch, mails=[];
  globalThis.fetch=async(url,init)=>{assert.equal(url,'https://api.resend.com/emails');mails.push(init);return Response.json({id:'email-'+mails.length});};
  const env=environment();
  try {await callback(env,mails);} finally {globalThis.fetch=original;env.sqlite.close();}
}

test('healthy baseline sends nothing; repeated same issue is deduplicated across checks',async()=>usingMail(async(env,mails)=>{
  await update(env,1,[]);await deliverNotifications(env);assert.equal(mails.length,0);
  await update(env,2,[issue()]);await deliverNotifications(env);
  await update(env,3,[{key:'a',text:'同一異常換了說明'}]);await deliverNotifications(env);
  assert.equal(mails.length,1);
}));

test('partial resolution is quiet; complete recovery sends once; recurrence is a new incident',async()=>usingMail(async(env,mails)=>{
  await update(env,1,[issue('a'),issue('b')]);await deliverNotifications(env);
  await update(env,2,[issue('b')]);await deliverNotifications(env);assert.equal(mails.length,1);
  await update(env,3,[]);await deliverNotifications(env);assert.equal(mails.length,2);
  assert.match(JSON.parse(mails[1].body).subject,/已恢復正常/);
  await update(env,4,[]);await deliverNotifications(env);assert.equal(mails.length,2);
  await update(env,5,[issue('b')]);await deliverNotifications(env);assert.equal(mails.length,3);
  assert.notEqual(mails[0].headers['Idempotency-Key'],mails[2].headers['Idempotency-Key']);
}));

test('new problem sends only the newly added issue',async()=>usingMail(async(env,mails)=>{
  await update(env,1,[issue('a')]);await deliverNotifications(env);
  await update(env,2,[issue('a'),issue('b')]);await deliverNotifications(env);
  const body=JSON.parse(mails[1].body).text;assert.match(body,/異常 b/);assert.doesNotMatch(body,/異常 a/);
}));

test('stale success and concurrent duplicate reports cannot produce duplicate mail or false recovery',async()=>usingMail(async(env,mails)=>{
  await Promise.all([update(env,5,[issue()]),update(env,5,[issue()])]);
  await update(env,4,[]);await Promise.all([deliverNotifications(env),deliverNotifications(env)]);
  assert.equal(mails.length,1);assert.match(JSON.parse(mails[0].body).subject,/發現異常/);
}));

test('failed send retries the identical body and provider idempotency key',async()=>{
  const original=globalThis.fetch, env=environment(), calls=[];
  globalThis.fetch=async(url,init)=>{calls.push(init);return calls.length===1?Response.json({error:'temporary'},{status:503}):Response.json({id:'accepted'});};
  try{
    await update(env,1,[issue()]);await assert.rejects(deliverNotifications(env));
    await deliverNotifications(env);assert.equal(calls.length,2);
    assert.equal(calls[0].headers['Idempotency-Key'],calls[1].headers['Idempotency-Key']);
    assert.equal(calls[0].body,calls[1].body);
    await deliverNotifications(env);assert.equal(calls.length,2);
  }finally{globalThis.fetch=original;env.sqlite.close();}
});

test('pending mail is not blindly resent outside provider idempotency window',async()=>usingMail(async(env,mails)=>{
  await update(env,1,[issue()]);env.sqlite.prepare('UPDATE alert_outbox SET created=?').run(Date.now()-25*3600000);
  await assert.rejects(deliverNotifications(env),/安全重試期限/);assert.equal(mails.length,0);
}));

test('successful workflow without its matching health report cannot announce recovery',async()=>usingMail(async(env,mails)=>{
  await update(env,1,[issue()]);await deliverNotifications(env);
  await assert.rejects(notificationReport({run:{id:99,number:2,attempt:1,conclusion:'success'}},env),/缺少本次/);
  assert.equal(mails.length,1);
}));

test('production reports recognize retained sources, missing data, recovery, and repeated delivery',async()=>usingMail(async(env,mails)=>{
  const report=(runId,health)=>env.sqlite.prepare('INSERT OR REPLACE INTO reports VALUES(1,?,?)').run('2026-12-10',JSON.stringify({run_id:runId,health}));
  report('11',{issues:[{source:'stamps',id:'x',kind:'missing-mailing-information',title:'活動'}],sources:{stamps:{status:'retained'}}});
  await notificationReport({run:{id:'11',number:11,attempt:1,conclusion:'failure'}},env);
  report('12',{issues:[],sources:{stamps:{status:'ok'}}});
  await notificationReport({run:{id:'12',number:12,attempt:1,conclusion:'success'}},env);
  await notificationReport({run:{id:'12',number:12,attempt:1,conclusion:'success'}},env);
  assert.equal(mails.length,2);assert.match(JSON.parse(mails[1].body).subject,/已恢復正常/);
}));

test('disabled configuration does not change alert state or send mail',async()=>usingMail(async(env,mails)=>{
  env.ALERTS_ENABLED='false';assert.deepEqual(await notificationReport({},env),{enabled:false});assert.equal(mails.length,0);
}));

test('superseded workflow cannot send an outdated failure after a newer health check',async()=>usingMail(async(env,mails)=>{
  env.sqlite.prepare('INSERT INTO reports VALUES(1,?,?)').run('2026-12-10',JSON.stringify({run_id:'30',run_number:30,run_attempt:1,health:{issues:[],sources:{}}}));
  const result=await notificationReport({run:{id:'29',number:29,attempt:1,conclusion:'failure'}},env);
  assert.equal(result.ignored,true);assert.equal(mails.length,0);
}));

test('issue fingerprint ignores changing timestamps and exception wording',()=>{
  const a=alertItems({sources:{stamps:{status:'retained',error:'timeout first'}},issues:[]},'failure');
  const b=alertItems({sources:{stamps:{status:'retained',error:'timeout second'}},issues:[]},'failure');
  assert.deepEqual(a,b);
});

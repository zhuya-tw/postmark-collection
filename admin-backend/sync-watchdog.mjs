import { alertItems, deliverNotifications, notificationReady, updateAlertState } from './notifications.mjs';

const workflow = 'https://api.github.com/repos/zhuya-tw/postmark-collection/actions/workflows/publish.yml';
const runsPage = 'https://github.com/zhuya-tw/postmark-collection/actions/workflows/publish.yml';
const minute = 60_000;
const day = 1440 * minute;
const scheduledMinutes = [33, 273, 513, 753]; // UTC, matching publish.yml.
const grace = 90 * minute;
const retryTimeout = 90 * minute;
const stream = 'production';

export function dueSlot(now) {
  const cutoff = now - grace;
  const midnight = Math.floor(cutoff / day) * day;
  return midnight + (scheduledMinutes.findLast(value => midnight + value * minute <= cutoff)
    ?? scheduledMinutes.at(-1) - 1440) * minute;
}

export function watchdogEnabled(env) {
  return Boolean(env.SYNC_DISPATCH_TOKEN) && notificationReady(env);
}

export function syncDecision(runs, report, episode, now) {
  const latest = runs.find(run => run.status === 'completed');
  const checked = Date.parse(report?.health?.checked_at);
  const recent = report && Number.isFinite(checked) && checked >= dueSlot(now);
  const healthy = recent && latest?.status === 'completed' && latest.conclusion === 'success'
    && String(latest.id) === String(report.run_id)
    && latest.run_attempt === report.run_attempt && !alertItems(report.health, 'success').length;
  if (healthy) return { action: 'healthy', run: latest };
  if (episode) {
    const retry = runs.find(run => run.display_title === '補跑郵戳同步 ' + episode.id);
    if ((retry?.status === 'completed' && retry.conclusion !== 'success') ||
        now - episode.started >= retryTimeout)
      return { action: 'alert', run: retry };
    return { action: 'wait' };
  }
  if (runs.some(run => run.status !== 'completed')) return { action: 'wait' };
  return { action: 'dispatch' };
}

async function github(env, suffix, init = {}) {
  return fetch(workflow + suffix, {
    ...init,
    headers: {
      Authorization: 'Bearer ' + env.SYNC_DISPATCH_TOKEN,
      Accept: 'application/vnd.github+json',
      'Content-Type': 'application/json',
      'User-Agent': 'PostmarkCollection/1.0',
    },
    signal: AbortSignal.timeout(15_000),
  });
}

export async function checkSync(env, now = Date.now()) {
  if (!watchdogEnabled(env)) return;
  // One durable episode per outage. Reserving it before dispatch prevents duplicate
  // runs if overlapping ticks occur or the dispatch response is lost.
  await env.DB.prepare('CREATE TABLE IF NOT EXISTS sync_retry (singleton INTEGER PRIMARY KEY CHECK(singleton=1), id TEXT NOT NULL, started INTEGER NOT NULL)').run();
  const episode = await env.DB.prepare('SELECT id,started FROM sync_retry WHERE singleton=1').first();
  const saved = await env.DB.prepare('SELECT payload FROM reports WHERE id=1').first();
  const report = saved ? JSON.parse(saved.payload) : null;
  let runs;
  try {
    const response = await github(env, '/runs?branch=main&per_page=20');
    if (!response.ok) throw new Error('GitHub run listing unavailable');
    runs = (await response.json()).workflow_runs;
    if (!Array.isArray(runs)) throw new Error('Invalid GitHub run listing');
  } catch {
    // Listing failures alone do not prove that a sync failed. A stale report
    // still needs one dispatch attempt, even if GitHub cannot list runs.
    if (!episode && Date.parse(report?.health?.checked_at) >= dueSlot(now)) return;
    runs = [];
  }
  const decision = syncDecision(runs, report, episode, now);
  if (decision.action === 'wait') return;
  // The existing notification stream uses run-number cursors. Use an independent
  // stream and time cursor for watchdog incidents with no GitHub run ID.
  const alertStream = 'sync-watchdog';
  const send = async (items, url) => {
    await updateAlertState(env, alertStream, now, items, url);
    await deliverNotifications(env, alertStream);
  };
  if (decision.action === 'healthy') {
    if (episode) {
      await send([], runsPage);
      await env.DB.prepare('DELETE FROM sync_retry WHERE singleton=1 AND id=?').bind(episode.id).run();
    }
    // Resolve any notices sent by the legacy callback before activation.
    if (decision.run) {
      await updateAlertState(env, stream, decision.run.run_number*1000+decision.run.run_attempt, [], runsPage);
      await deliverNotifications(env, stream);
    }
    return;
  }
  if (decision.action === 'alert') {
    const retry = decision.run;
    const matched = retry && String(retry.id) === String(report?.run_id) && retry.run_attempt === report?.run_attempt;
    const issues = matched ? alertItems(report.health, retry.conclusion) : [];
    const details = issues.length ? '\n'+issues.map(item=>item.text).join('\n') : '';
    const notice = {key:'sync/retry-failed',text:'自動補跑未能恢復郵戳同步，請查看工作流程與管理報告。'+details};
    await send([notice], retry ? 'https://github.com/zhuya-tw/postmark-collection/actions/runs/'+retry.id : runsPage);
    return;
  }
  const id = crypto.randomUUID();
  const reservation = await env.DB.prepare('INSERT OR IGNORE INTO sync_retry VALUES (1,?,?)').bind(id,now).run();
  if (!Number(reservation.meta?.changes ?? reservation.changes)) return;
  try {
    const response = await github(env, '/dispatches', {method:'POST',body:JSON.stringify({ref:'main',inputs:{watchdog_id:id}})});
    if (response.ok || response.status >= 500) return;
    // A definite rejection cannot have queued a run. Ambiguous connection
    // failures are checked by run title until the deadline instead.
    await send([{key:'sync/retry-failed',text:'GitHub 拒絕啟動自動補跑（HTTP '+response.status+'）。'}], runsPage);
  } catch {
    // Keep the reservation and let the next tick reconcile the outcome.
  }
}

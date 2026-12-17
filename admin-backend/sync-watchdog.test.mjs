import test from 'node:test';
import assert from 'node:assert/strict';
import { dueSlot, syncDecision, watchdogEnabled } from './sync-watchdog.mjs';

const now = Date.parse('2026-12-17T09:52:00Z');
const failed = {id:1, run_attempt:1, status:'completed', conclusion:'failure'};
const successful = {...failed, id:2, conclusion:'success'};
const report = {run_id:'2', run_attempt:1, health:{checked_at:'2026-12-17T09:40:00Z',issues:[]}};
const episode = {id:'example', started:now-20*60_000};

test('skip a normal overnight gap and wait 90 minutes before declaring a missed slot', () => {
  assert.equal(new Date(dueSlot(Date.parse('2026-12-17T01:46:00Z'))).toISOString(), '2026-12-16T12:17:00.000Z');
  assert.equal(new Date(dueSlot(Date.parse('2026-12-17T01:47:00Z'))).toISOString(), '2026-12-17T00:17:00.000Z');
});

test('stale, failed and missing runs request a retry; an active sync does not', () => {
  assert.equal(syncDecision([], null, null, now).action, 'dispatch');
  assert.equal(syncDecision([failed], null, null, now).action, 'dispatch');
  assert.equal(syncDecision([successful], {...report,health:{checked_at:'2026-12-17T05:52:00Z'}}, null, now).action, 'dispatch');
  assert.equal(syncDecision([{...failed,status:'in_progress'}], null, null, now).action, 'wait');
});

test('a successful retry with its matching recent report ends the incident without error mail', () => {
  assert.equal(syncDecision([successful], report, episode, now).action, 'healthy');
  assert.equal(syncDecision([successful], {...report, run_attempt:2}, episode, now).action, 'wait');
});

test('wait for the correlated retry, then alert only on completion with issues or timeout', () => {
  assert.equal(syncDecision([failed], null, episode, now).action, 'wait');
  const display_title = '補跑郵戳同步 '+episode.id;
  assert.equal(syncDecision([{...failed,display_title,status:'queued'}], null, episode, now).action, 'wait');
  assert.equal(syncDecision([{...failed,display_title}], null, episode, now).action, 'alert');
  assert.equal(syncDecision([], null, {...episode,started:now-90*60_000}, now).action, 'alert');
});

test('watchdog cannot replace existing alerts without both dispatch and mail credentials', () => {
  assert.equal(watchdogEnabled({SYNC_DISPATCH_TOKEN:'token'}), false);
  assert.equal(watchdogEnabled({SYNC_DISPATCH_TOKEN:'token',RESEND_API_KEY:'key',ALERTS_ENABLED:'true',ALERT_EMAIL_TO:'owner@example.com'}), true);
});

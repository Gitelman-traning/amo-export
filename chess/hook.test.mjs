import assert from 'node:assert/strict';
import test from 'node:test';
import {DatabaseSync} from 'node:sqlite';
import {parseHook,inbox,sendDuplicateAlert} from './hook.mjs';
import {dateSerial} from './sync.mjs';
const account='42';
function delivery(action,fields) {
  return new URLSearchParams([['account[id]',account],...Object.entries(fields).map(([k,v])=>['leads['+action+'][0]'+k,String(v)])]).toString();
}
test('assignment must match pipeline and stage and survives duplicate delivery',()=>{
  const d=delivery('status',{'[id]':22,'[status_id]':70705178,'[pipeline_id]':8733326});
  assert.throws(()=>parseHook(d,'999'));
  assert.deepEqual(parseHook(d.replace('8733326','9701010'),account),[]);
  const db=new DatabaseSync(':memory:'),q=inbox(db);
  q.accept(parseHook(d,account),new Map());const first=q.batch();
  q.accept(parseHook(d,account),new Map());q.done(first);
  assert.equal(q.batch().length,1);assert.equal(q.batch()[0].assigned,1);
  q.done(q.batch());assert.equal(q.batch().length,0);db.close();
});
test('only tracked deals are checked for genuine, cleared or unspecified date changes',()=>{
  const db=new DatabaseSync(':memory:'),q=inbox(db),tracked=new Map([[22,dateSerial(1800000000)]]);
  const make=value=>parseHook(delivery('update',{'[id]':22,'[custom_fields][3][id]':1426301,'[custom_fields][3][values][0][value]':value}),account);
  assert.equal(q.accept(make(1800000000),tracked),0);
  assert.equal(q.accept(make(1800000100),new Map()),0);
  for(const ev of [make(1800000100),make(''),parseHook(delivery('update',{'[id]':22}),account)]) {
    assert.equal(q.accept(ev,tracked),1);q.done(q.batch());
  }
  q.requestAudit();q.requestAudit();assert.ok(q.needsAudit());q.finishAudit();assert.equal(q.needsAudit(),false);
  db.close();
});

test('a duplicate is reported once and released for a full refresh after repair',()=>{
  const db=new DatabaseSync(':memory:'), q=inbox(db);
  const repeated=new Map([[31,[4,8]]]);
  q.observeDuplicates(repeated);
  const alerts=q.pendingAlerts();
  assert.deepEqual(alerts.map(r=>[r.id,r.sheet_rows]),[[31,'4, 8']]);
  q.observeDuplicates(repeated);
  assert.equal(q.pendingAlerts().length,1);
  q.alertSent(alerts[0]);
  const reopened=inbox(db);
  reopened.observeDuplicates(repeated);
  assert.equal(reopened.pendingAlerts().length,0);
  assert.equal(reopened.batch().length,0);
  reopened.observeDuplicates(new Map());
  assert.deepEqual(reopened.batch().map(r=>[r.id,r.assigned]),[[31,1]]);
  reopened.observeDuplicates(repeated);
  assert.equal(reopened.pendingAlerts().length,1);
  db.close();
});

test('duplicate report requires Telegram to confirm delivery',async t=>{
  const env={CHESS_REPORT_BOT_TOKEN:'fixture',CHESS_REPORT_CHAT_ID:'42'};
  for(const [k,v] of Object.entries(env)){
    const prior=process.env[k];process.env[k]=v;
    t.after(()=>{if(prior===undefined)delete process.env[k];else process.env[k]=prior;});
  }
  let ok=false;
  t.mock.method(globalThis,'fetch',async(url,opts)=>{
    assert.equal(url,'https://api.telegram.org/botfixture/sendMessage');
    const payload=JSON.parse(opts.body);
    assert.equal(payload.chat_id,'42');assert.match(payload.text,/123 — строки 4, 8/);
    return Response.json({ok});
  });
  const alerts=[{id:123,sheet_rows:'4, 8'}];
  await assert.rejects(sendDuplicateAlert(alerts),/Telegram HTTP/);
  ok=true;await sendDuplicateAlert(alerts);
});

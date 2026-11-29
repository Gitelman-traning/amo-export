import assert from 'node:assert/strict';
import test from 'node:test';
import {DatabaseSync} from 'node:sqlite';
import {parseHook,inbox} from './hook.mjs';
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

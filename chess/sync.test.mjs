import assert from 'node:assert/strict';
import test from 'node:test';
import {collectEvent,makeRow} from './sync.mjs';

test('only first-line appointments qualify a new row; reschedules update tracked IDs',()=>{
  const seen=new Map();
  const move=(pipeline,id,at)=>collectEvent(seen,{type:'lead_status_changed',entity_id:11,created_at:at,value_after:[{lead_status:{pipeline_id:pipeline,id}}]});
  move(9701010,70705178,1); move(8733326,143,2);
  assert.equal(seen.size,0);
  collectEvent(seen,{type:'custom_field_1426301_value_changed',entity_id:11});
  assert.deepEqual(seen.get(11),{first:Infinity,dateChanged:true});
  move(8733326,70705178,5);move(8733326,70705178,3);
  assert.deepEqual(seen.get(11),{first:3,dateChanged:true});
});
test('chessboard keeps website before company, main contact and Moscow time',()=>{
  const lead={id:123,_embedded:{contacts:[{id:1},{id:2,is_main:true}]},custom_fields_values:[
    [1444259,'example.test'],[1442745,'Company'],[1426297,'5'],[1442933,'30,5'],
    [1426301,Date.parse('2026-11-28T08:00:00Z')/1000]
  ].map(([field_id,value])=>({field_id,values:[{value}]}))};
  const row=makeRow(lead,{first_name:'А'});
  assert.deepEqual(row.slice(0,10),['123','А','',5,30.5,'','','example.test','Company',2]);
  assert.ok(Math.abs(row[10]-(46354+11/24))<1e-8);
  assert.deepEqual(makeRow({id:123},null).slice(9),['','']);
});

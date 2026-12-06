import assert from 'node:assert/strict';
import test from 'node:test';
import {generateKeyPairSync} from 'node:crypto';
import {syncCandidates,dateSerial} from './sync.mjs';

test('one stored row across assignment, duplicate, reschedule and clearing the date',async t=>{
  const fixture=[['ID','Имя','Должность','Кол-во сотрудников','Оборот компани (млн рублей в год)','Ниша (список)','Ниша','компания название','Сайт','ID контакта','Дата и время диагностики']];
  const formula=[['ID']], writes=[];
  const lead={id:123,_embedded:{contacts:[{id:222,is_main:true}]},custom_fields_values:[]};
  const date=value=>{lead.custom_fields_values=value?[{field_id:1426301,values:[{value}]}]:[];};
  const asJson=body=>new Response(JSON.stringify(body),{status:200});
  const {privateKey}=generateKeyPairSync('rsa',{modulusLength:2048,privateKeyEncoding:{format:'pem',type:'pkcs8'},publicKeyEncoding:{format:'pem',type:'spki'}});
  const keys={CHESS_SHEET_ID:'fixture',CHESS_SHEET_GID:'10',GOOGLE_SA_JSON_B64:Buffer.from(JSON.stringify({private_key:privateKey,client_email:'test@example.invalid'})).toString('base64')};
  for(const [k,v] of Object.entries(keys)){const old=process.env[k];process.env[k]=v;t.after(()=>{if(old===undefined)delete process.env[k];else process.env[k]=old;});}
  t.mock.method(globalThis,'fetch',async(url,options)=>{
    const path=new URL(url);
    if(path.hostname==='oauth2.googleapis.com')return asJson({access_token:'test'});
    if(path.pathname==='/api/v4/leads')return asJson({_embedded:{leads:[lead]}});
    if(path.pathname==='/api/v4/contacts')return asJson({_embedded:{contacts:[{id:222,first_name:'Пример'}]}});
    if(path.pathname.endsWith(':batchUpdate')){
      for(const req of JSON.parse(options.body).requests){
        if(!req.updateCells)continue;
        const {start,rows}=req.updateCells;
        const index=start.rowIndex;fixture[index]??=[];formula[index]??=[];
        for(const [n,c] of rows[0].values.entries()){
          const i=start.columnIndex+n,v=c.userEnteredValue??{};
          if(v.formulaValue){formula[index][i]=v.formulaValue;fixture[index][i]='123';}
          else fixture[index][i]=v.stringValue??v.numberValue??'';
        }
        writes.push([index,start.columnIndex,rows[0].values.length]);
      }
      return asJson({});
    }
    if(path.pathname.includes('/values/'))return asJson({values:path.searchParams.get('valueRenderOption')==='FORMULA'?formula:fixture});
    if(path.pathname==='/v4/spreadsheets/fixture')return asJson({properties:{locale:'ru_RU',timeZone:'Europe/Moscow'},sheets:[{properties:{sheetId:10,title:'Лист',gridProperties:{rowCount:fixture.length}}}]});
    throw Error('Unknown test endpoint');
  });
  const assigned=new Map([[123,{first:1}]]),changed=new Map([[123,{first:Infinity}]]);
  date(1800000000);
  await syncCandidates(changed,'test',true);assert.equal(fixture.length,1);
  await syncCandidates(assigned,'test',true);await syncCandidates(assigned,'test',true);
  assert.equal(fixture.length,2);assert.equal(fixture[1][10],dateSerial(1800000000));
  const rest=fixture[1].slice(0,10);
  date(1800086400);await syncCandidates(changed,'test',true);
  assert.equal(fixture[1][10],dateSerial(1800086400));
  date(null);await syncCandidates(changed,'test',true);
  assert.equal(fixture[1][10],'');assert.deepEqual(fixture[1].slice(0,10),rest);
  assert.deepEqual(writes,[[1,0,11],[1,10,1],[1,10,1]]);

  const twin=['124','Другая сделка'];
  fixture.push([...twin],[...twin]);
  const candidates=new Map([[124,{first:0}],[123,{first:0}]]);
  let seen;
  date(1800172800);
  const result=await syncCandidates(candidates,'test',true,duplicates=>{seen=duplicates;});
  assert.deepEqual(result.duplicateIds,[124]);
  assert.deepEqual(seen.get(124),[3,4]);
  assert.deepEqual(result.updated,[123]);
  assert.deepEqual(fixture.slice(2),[twin,twin]);
});

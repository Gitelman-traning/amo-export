import {createSign} from 'node:crypto';
import {readFile, rename, writeFile} from 'node:fs/promises';
import {parseArgs} from 'node:util';
import {pathToFileURL} from 'node:url';

export const PIPELINE = 8733326, ASSIGNED = 70705178, DIAG = 1426301;
const DAY = 86400, MOSCOW = 10800;
const AMO = 'https://pavelgitelman.amocrm.ru';
const HEADERS = ['ID','Имя','Должность','Кол-во сотрудников','Оборот компани (млн рублей в год)','Ниша (список)','Ниша','компания название','Сайт','ID контакта','Дата и время диагностики'];
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

async function json(url, options = {}) {
  let res;
  try {
    res=await fetch(url, {...options, signal: AbortSignal.timeout(40000), redirect: 'error'});
  } catch(error) {
    throw Error(new URL(url).hostname+' '+(error.cause?.code??error.name));
  }
  if (!res.ok) {
    const host=new URL(url).hostname;
    const detail=host==='sheets.googleapis.com' ? (await res.json().catch(()=>({}))).error?.message : '';
    throw Error(host+' HTTP '+res.status+(detail?' '+detail.slice(0,450):''));
  }
  return res.status === 204 ? {} : res.json();
}
async function googleToken(account) {
  const encode = obj => Buffer.from(JSON.stringify(obj)).toString('base64url');
  const now = Math.floor(Date.now()/1000);
  const unsigned = encode({alg:'RS256',typ:'JWT'}) + '.' + encode({iss:account.client_email, scope:'https://www.googleapis.com/auth/spreadsheets',
    aud:'https://oauth2.googleapis.com/token', iat:now, exp:now+3600});
  const signature = createSign('RSA-SHA256').update(unsigned).sign(account.private_key, 'base64url');
  const data = await json('https://oauth2.googleapis.com/token', {method:'POST',body:new URLSearchParams({
    grant_type:'urn:ietf:params:oauth:grant-type:jwt-bearer', assertion:unsigned+'.'+signature})});
  return data.access_token;
}

async function amo(path, params, token) {
  const url = new URL('/api/v4/'+path,AMO);
  for (const [k,v] of Object.entries(params)) for (const item of [].concat(v)) url.searchParams.append(k,item);
  await pause(350);
  return json(url,{headers:{Authorization:'Bearer '+token}});
}
export function collectEvent(candidates,e) {
  const id = Number(e.entity_id);
  if (!Number.isSafeInteger(id) || id <= 0) return;
  const target = e.value_after?.find(v=>v.lead_status)?.lead_status;
  const assigned = e.type==='lead_status_changed' && target?.pipeline_id===PIPELINE && target.id===ASSIGNED;
  if (!assigned && e.type!=='custom_field_'+DIAG+'_value_changed') return;
  const prior = candidates.get(id) ?? {first:Infinity, dateChanged:false};
  if (assigned) prior.first=Math.min(prior.first,e.created_at);
  else prior.dateChanged=true;
  candidates.set(id,prior);
}
async function candidatesSince(start,end,token) {
  const candidates = new Map();
  for(let from=start;from<=end;from+=DAY) {
    // amo returns only one stream when these two types are combined.
    for (const type of ['lead_status_changed','custom_field_'+DIAG+'_value_changed']) {
      const params={'filter[entity]':'lead','filter[type]':type,'filter[created_at][from]':from,'filter[created_at][to]':Math.min(end,from+DAY-1),limit:100};
      for(let page=1;;page++) {
        const data=await amo('events',{...params,page},token);
        for(const event of data._embedded?.events??[]) collectEvent(candidates,event);
        if(!data._links?.next) break;
        if(page>=500) throw Error('Too many event pages; cursor retained');
      }
    }
  }
  return candidates;
}
export async function byIds(path,ids,token,extra={}) {
  const out = new Map();
  for(let i=0;i<ids.length;i+=50) {
    const data = await amo(path,{'filter[id][]':ids.slice(i,i+50),limit:250,...extra},token);
    for(const obj of data._embedded?.[path]??[]) out.set(obj.id,obj);
  }
  return out;
}
function mainContact(lead) {
  const contacts=lead._embedded?.contacts??[];
  return (contacts.find(c=>c.is_main)??contacts[0])?.id;
}
function field(lead,id) {
  return lead.custom_fields_values?.find(f=>f.field_id===id)?.values?.[0]?.value??'';
}
function numeric(v) {
  const s=String(v).trim().replace(',','.');
  return s && /^-?\d+(\.\d+)?$/.test(s) ? Number(s) : v;
}
export function dateSerial(v) {
  if(v==='') return '';
  const n=Number(v);
  if(!Number.isFinite(n)||n<=0) throw Error('Invalid diagnostic timestamp');
  return 25569+(n+MOSCOW)/DAY;
}
export function makeRow(lead,contact) {
  return [String(lead.id),contact?.first_name??'',field(lead,1444185),numeric(field(lead,1426297)),numeric(field(lead,1442933)),
    field(lead,1442673),field(lead,1447471),field(lead,1444259),field(lead,1442745),mainContact(lead)??'',dateSerial(field(lead,DIAG))];
}
function same(a,b) {
  return (typeof a==='number' && typeof b==='number') ? Math.abs(a-b)<1e-8 : String(a??'')===String(b??'');
}
function update(sheetId,rowIndex,col,values) {
  const cells=values.map((v,i)=>{
    const c=col+i;
    if(c===0) return {userEnteredValue:{formulaValue:'=HYPERLINK("'+AMO+'/leads/detail/'+v+'"; "'+v+'")'}};
    if(v==='') return {};
    return {userEnteredValue:typeof v==='number'?{numberValue:v}:{stringValue:String(v)}};
  });
  return {updateCells:{start:{sheetId,rowIndex,columnIndex:col},rows:[{values:cells}],fields:'userEnteredValue'}};
}
function day(ts) {return new Date((ts+MOSCOW)*1000).toISOString().slice(0,10);}
export async function secret(name) {
  if(process.env[name]) return process.env[name].trim();
  if(process.env.CREDENTIALS_DIRECTORY) return (await readFile(process.env.CREDENTIALS_DIRECTORY+'/'+name,'utf8')).trim();
  throw Error('Missing '+name);
}
async function stateAt(file) {
  if(!file) return {};
  try {return JSON.parse(await readFile(file,'utf8'));} catch(e) {if(e.code==='ENOENT') return {};throw e;}
}
async function openSheet() {
    const id=process.env.CHESS_SHEET_ID;
    const gid=Number(process.env.CHESS_SHEET_GID);
    if(!id||!Number.isSafeInteger(gid)) throw Error('Missing sheet configuration');
    const account=JSON.parse(Buffer.from(await secret('GOOGLE_SA_JSON_B64'),'base64').toString());
    const headers={Authorization:'Bearer '+await googleToken(account),'Content-Type':'application/json'};
    const base='https://sheets.googleapis.com/v4/spreadsheets/'+encodeURIComponent(id);
    const meta=await json(base+'?fields=properties(locale,timeZone),sheets(properties(sheetId,title,gridProperties(rowCount)))',{headers});
    const sheet=meta.sheets.map(s=>s.properties).find(s=>s.sheetId===gid);
    if(!sheet || meta.properties.locale!=='ru_RU' || meta.properties.timeZone!=='Europe/Moscow') throw Error('Unexpected sheet or locale');
    const name="'"+sheet.title.replaceAll("'","''")+"'";
    const values=async(range,render='UNFORMATTED_VALUE')=>(await json(base+'/values/'+encodeURIComponent(name+'!'+range)+'?valueRenderOption='+render,{headers})).values??[];
    return {headers,base,sheet,gid,values};
}
function sheetIndex(rows) {
  const positions=new Map(), duplicates=new Map();
  for(let i=1;i<rows.length;i++) {
    if(!rows[i][0]) continue;
    const id=Number(rows[i][0]);
    if(!Number.isSafeInteger(id)||id<=0) throw Error('Invalid sheet ID on row '+(i+1));
    if(!positions.has(id)) {positions.set(id,i);continue;}
    if(!duplicates.has(id)) duplicates.set(id,[positions.get(id)+1]);
    duplicates.get(id).push(i+1);
  }
  return {positions,duplicates};
}
export async function loadTracked(observeDuplicates) {
  const {values,sheet}=await openSheet();
  const rows=await values('A1:K'+sheet.gridProperties.rowCount);
  if(!HEADERS.every((v,i)=>String(rows[0]?.[i]??'').trim()===v)) throw Error('Sheet headers changed');
  const {positions,duplicates}=sheetIndex(rows);
  observeDuplicates?.(duplicates);
  return new Map(Array.from(positions,([id,i])=>[id,rows[i][10]??'']));
}
export function leadDate(lead) {return dateSerial(field(lead,DIAG));}
export async function syncCandidates(candidates,token,apply,observeDuplicates) {
  const report={candidates:candidates.size,added:[],updated:[],missing:[]};
  if(candidates.size) {
    const {headers,base,sheet,gid,values}=await openSheet();
    const rows=await values('A1:K'+sheet.gridProperties.rowCount);
    if(!HEADERS.every((v,i)=>String(rows[0]?.[i]??'').trim()===v)) throw Error('Sheet headers changed');
    const {positions,duplicates}=sheetIndex(rows);
    if(apply) observeDuplicates?.(duplicates);
    if(duplicates.size) report.duplicateIds=[...duplicates.keys()];
    const ordered=[...candidates].filter(([k,c])=>!duplicates.has(k)&&(Number.isFinite(c.first)||positions.has(k))).sort((a,b)=>a[1].first-b[1].first||a[0]-b[0]);
    const leads=await byIds('leads',ordered.map(([k])=>k),token,{with:'contacts'});
    const contactIds=[...new Set(ordered.filter(([k,c])=>leads.has(k)&&Number.isFinite(c.first)).map(([k])=>mainContact(leads.get(k))).filter(Boolean))];
    const contacts=await byIds('contacts',contactIds,token);
    let next=rows.length;
    const requests=[],checks=[];
    for(const [k,c] of ordered) {
      const lead=leads.get(k);
      if(!lead){report.missing.push(k);continue;}
      const existing=positions.get(k), index=existing??next;
      const full=Number.isFinite(c.first);
      const cid=mainContact(lead);
      if(full && cid && !contacts.has(cid)) throw Error('Main contact unavailable for deal '+k);
      const row=makeRow(lead,contacts.get(cid));
      const first=full?0:10, expected=row.slice(first);
      if(existing!==undefined && expected.every((v,i)=>same(v,rows[index][first+i]))) continue;
      requests.push(update(gid,index,first,expected));
      if(existing===undefined) {
        next++;
        requests.push({repeatCell:{range:{sheetId:gid,startRowIndex:index,endRowIndex:index+1,startColumnIndex:10,endColumnIndex:11},
          cell:{userEnteredFormat:{numberFormat:{type:'DATE_TIME',pattern:'yyyy-mm-dd hh:mm:ss'}}},fields:'userEnteredFormat.numberFormat'}});
        report.added.push(k);
      } else report.updated.push(k);
      checks.push({k,index,first,expected});
    }
    if(next>sheet.gridProperties.rowCount) requests.unshift({appendDimension:{sheetId:gid,dimension:'ROWS',length:next-sheet.gridProperties.rowCount}});
    if(apply&&requests.length){
      await json(base+':batchUpdate',{method:'POST',headers,body:JSON.stringify({requests})});
      const stored=await values('A1:K'+next);
      for(const {k,index,first,expected} of checks) if(!same(stored[index]?.[0],k)||!expected.every((v,i)=>same(v,stored[index]?.[first+i]))) throw Error('Verification failed for '+k);
      if(checks.some(c=>c.first===0)) {
        const links=await values('A1:A'+next,'FORMULA');
        for(const {k,index,first} of checks) if(first===0&&!String(links[index]?.[0]).includes(AMO+'/leads/detail/'+k+'"')) throw Error('Missing deal hyperlink for '+k);
      }
    }
    report.totalBefore=positions.size;
  }
  return report;
}
export async function run({from,stateFile,apply=false,observeDuplicates}) {
  if(!stateFile&&!from) throw Error('Provide --state or --from');
  const state=await stateAt(stateFile), end=Math.floor(Date.now()/1000)-3, today=day(end);
  const reconcile=state.auditDay!==today;
  const floor=Date.parse((from??process.env.CHESS_START_DATE)+'T00:00:00+03:00')/1000;
  if(!Number.isSafeInteger(floor)||floor>end) throw Error('Invalid start date');
  const start=from?floor:Math.max(floor,Math.min((state.cursor??floor)-120,reconcile?end-2*DAY:end));
  const token=(await secret('AMO_TOKEN_REPORTS')).replace(/^Bearer\s+/i,'');
  const candidates=await candidatesSince(start,end,token);
  const report=await syncCandidates(candidates,token,apply,observeDuplicates);
  if(apply&&stateFile) {
    await writeFile(stateFile+'.tmp',JSON.stringify({cursor:end,auditDay:today}),{mode:0o600});
    await rename(stateFile+'.tmp',stateFile);
  }
  console.log(JSON.stringify({...report,from:new Date(start*1000).toISOString(),to:new Date(end*1000).toISOString(),dailyCheck:reconcile,mode:apply?'live':'preview'}));
}
if(process.argv[1] && import.meta.url===pathToFileURL(process.argv[1]).href) {
  const {values}=parseArgs({options:{from:{type:'string'},state:{type:'string'},apply:{type:'boolean',default:false}}});
  run({from:values.from,stateFile:values.state,apply:values.apply}).catch(e=>{console.error(e.message);process.exitCode=1;});
}

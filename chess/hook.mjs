import {createServer} from 'node:http';
import {timingSafeEqual} from 'node:crypto';
import {DatabaseSync} from 'node:sqlite';
import {pathToFileURL} from 'node:url';
import {ASSIGNED,DIAG,PIPELINE,secret,byIds,dateSerial,leadDate,loadTracked,syncCandidates,run} from './sync.mjs';

const positive=v=>/^\d+$/.test(v??'')&&Number.isSafeInteger(Number(v))&&Number(v)>0;
const almostSame=(a,b)=>a===''||b===''?a===b:Math.abs(Number(a)-Number(b))<1e-8;
export function parseHook(body,account) {
  const params=new URLSearchParams(body);
  if(params.get('account[id]')!==String(account)) throw Error('account');
  const leads=new Map();
  for(const [key,value] of params) {
    const m=/^leads\[(status|update)\]\[(\d+)\]\[(id|status_id|old_status_id|pipeline_id|custom_fields)\](.*)$/.exec(key);
    if(!m) continue;
    const group=m[1]+':'+m[2], lead=leads.get(group)??{action:m[1],fields:new Map()};
    if(m[3]==='custom_fields') {
      const f=/^\[(\d+)\]\[(id|values)\](.*)$/.exec(m[4]);
      if(f) {
        const attr=lead.fields.get(f[1])??{};
        if(f[2]==='id'&&!f[3]) attr.id=value;
        if(f[2]==='values'&&f[3]==='[0][value]') attr.value=value;
        lead.fields.set(f[1],attr);
      }
    } else if(!m[4]) lead[m[3]]=value;
    leads.set(group,lead);
  }
  const result=[];
  for(const lead of leads.values()) {
    if(!positive(lead.id)) continue;
    if(lead.action==='status') {
      if(Number(lead.pipeline_id)===PIPELINE&&Number(lead.status_id)===ASSIGNED)
        result.push({id:Number(lead.id),kind:'assigned'});
      continue;
    }
    const field=[...lead.fields.values()].find(f=>Number(f.id)===DIAG);
    // Omitted fields may mean a partial payload or a cleared date. Re-read tracked leads.
    const ts=field?.value;
    const date=ts===''?'':positive(ts)?dateSerial(ts):undefined;
    result.push({id:Number(lead.id),kind:'update',date});
  }
  return result;
}

export function inbox(db) {
  db.exec('PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; CREATE TABLE IF NOT EXISTS inbox(id INTEGER PRIMARY KEY, assigned INTEGER NOT NULL, rev INTEGER NOT NULL); CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY CHECK(id=1))');
  const put=db.prepare('INSERT INTO inbox VALUES(?,?,1) ON CONFLICT(id) DO UPDATE SET assigned=max(assigned,excluded.assigned),rev=rev+1');
  const has=db.prepare('SELECT 1 FROM inbox WHERE id=?');
  const remove=db.prepare('DELETE FROM inbox WHERE id=? AND rev=?');
  db.exec('CREATE TABLE IF NOT EXISTS sheet_duplicates(id INTEGER PRIMARY KEY, sheet_rows TEXT NOT NULL, notified INTEGER NOT NULL DEFAULT 0)');
  return {
    accept(events,tracked) {
      db.exec('BEGIN IMMEDIATE');
      let count=0;
      try {
        // Within one delivery assignment takes precedence, independent of form field order.
        for(const event of events.filter(e=>e.kind==='assigned')) {put.run(event.id,1);count++;}
        for(const event of events.filter(e=>e.kind==='update')) {
          if(!has.get(event.id)&&(!tracked.has(event.id)||(event.date!==undefined&&almostSame(event.date,tracked.get(event.id)))))continue;
          put.run(event.id,0);count++;
        }
        db.exec('COMMIT');return count;
      }catch(e){db.exec('ROLLBACK');throw e;}
    },
    batch:()=>db.prepare('SELECT id,assigned,rev FROM inbox ORDER BY id LIMIT 100').all(),
    done:rows=>{for(const r of rows)remove.run(r.id,r.rev);},
    observeDuplicates(duplicates) {
      db.exec('BEGIN IMMEDIATE');
      try {
        // Clearing a duplicate releases a full refresh even if the original event is now outside the audit window.
        for(const {id} of db.prepare('SELECT id FROM sheet_duplicates').all()) {
          if(duplicates.has(id)) continue;
          put.run(id,1);
          db.prepare('DELETE FROM sheet_duplicates WHERE id=?').run(id);
        }
        const save=db.prepare('INSERT INTO sheet_duplicates(id,sheet_rows) VALUES(?,?) ON CONFLICT(id) DO UPDATE SET sheet_rows=excluded.sheet_rows');
        for(const [id,rows] of duplicates) save.run(id,rows.join(', '));
        db.exec('COMMIT');
      }catch(e){db.exec('ROLLBACK');throw e;}
    },
    pendingAlerts:()=>db.prepare('SELECT id,sheet_rows FROM sheet_duplicates WHERE notified=0 ORDER BY id LIMIT 20').all(),
    alertSent:row=>db.prepare('UPDATE sheet_duplicates SET notified=1 WHERE id=? AND sheet_rows=?').run(row.id,row.sheet_rows),
    requestAudit:()=>db.prepare('INSERT OR IGNORE INTO audit VALUES(1)').run(),
    needsAudit:()=>Boolean(db.prepare('SELECT 1 FROM audit').get()),
    finishAudit:()=>db.prepare('DELETE FROM audit WHERE id=1').run(),
  };
}

export async function sendDuplicateAlert(alerts) {
  const token=await secret('CHESS_REPORT_BOT_TOKEN');
  const chat=process.env.CHESS_REPORT_CHAT_ID;
  if(!chat) throw Error('Missing report chat');
  const lines=alerts.map(row=>'Сделка '+row.id+' — строки '+row.sheet_rows.split(', ').slice(0,8).join(', '));
  const text=['Шахматка 2026 · повтор ID на листе «АВТОВЫГРУЗКА»',...lines,
    'Сверьте строки и оставьте одну запись на сделку. Остальные сделки выгружаются.'].join('\n');
  const res=await fetch('https://api.telegram.org/bot'+token+'/sendMessage',{
    method:'POST',redirect:'error',signal:AbortSignal.timeout(12000),headers:{'Content-Type':'application/json'},
    body:JSON.stringify({chat_id:chat,text})
  }).catch(()=>{throw Error('Telegram connection failed');});
  if(!res.ok||!(await res.json()).ok) throw Error('Telegram HTTP '+res.status);
}

async function serve() {
  const account=process.env.CHESS_AMO_ACCOUNT, dir=process.env.STATE_DIRECTORY;
  if(!positive(account)||!dir) throw Error('Missing account or state directory');
  const key=await secret('AMO_CHESS_HOOK_KEY');
  if(!/^[A-Za-z0-9_-]{32,128}$/.test(key)) throw Error('Invalid webhook key');
  const endpoint=Buffer.from('/hooks/amo-chess/'+key);
  const token=(await secret('AMO_TOKEN_REPORTS')).replace(/^Bearer\s+/i,'');
  const queue=inbox(new DatabaseSync(dir+'/inbox.sqlite'));
  let tracked=await loadTracked(queue.observeDuplicates), busy=false, timer, retry=3000;
  let sending=false;
  async function notifyDuplicates() {
    if(sending) return;
    sending=true;
    try {
      const alerts=queue.pendingAlerts();
      if(!alerts.length) return;
      await sendDuplicateAlert(alerts);
      for(const row of alerts) queue.alertSent(row);
    }catch(e){console.error('Duplicate alert pending:',e.message);}
    finally{sending=false;}
  }
  setInterval(notifyDuplicates,60000).unref();
  void notifyDuplicates();
  function wake(delay=1500) {
    if(busy||timer)return;
    timer=setTimeout(()=>{timer=undefined;void drain();},delay);
  }
  async function drain() {
    if(busy)return;
    busy=true;
    let failed=false;
    try {
      if(queue.needsAudit()) {
        await run({stateFile:dir+'/audit.json',apply:true,observeDuplicates:queue.observeDuplicates});
        tracked=await loadTracked(queue.observeDuplicates);queue.finishAudit();
      }
      const batch=queue.batch();
      if(batch.length) {
        const changed=new Map(),updates=batch.filter(r=>!r.assigned&&tracked.has(r.id));
        const leads=await byIds('leads',updates.map(r=>r.id),token);
        for(const r of batch) {
          if(r.assigned) changed.set(r.id,{first:0});
          else if(leads.has(r.id)&&!almostSame(leadDate(leads.get(r.id)),tracked.get(r.id)))
            changed.set(r.id,{first:Infinity});
        }
        const result=await syncCandidates(changed,token,true,queue.observeDuplicates);
        if(changed.size) tracked=await loadTracked(queue.observeDuplicates);
        console.log(JSON.stringify({source:'webhook',assignments:batch.filter(r=>r.assigned).map(r=>r.id),checkedDates:updates.map(r=>r.id),...result}));
        queue.done(batch);
      }
      retry=3000;
    }catch(e){failed=true;console.error('Queue retained:',e.message);}
    finally {
      busy=false;
      if(failed){wake(retry);retry=Math.min(retry*2,300000);}
      else if(queue.batch().length||queue.needsAudit())wake(0);
    }
  }
  const server=createServer(async(req,res)=>{
    try {
      if(req.method==='POST'&&req.url==='/internal/reconcile') {
        queue.requestAudit();wake(0);res.writeHead(202).end();return;
      }
      const path=Buffer.from(req.url??'');
      if(req.method!=='POST'||path.length!==endpoint.length||!timingSafeEqual(path,endpoint)) {res.writeHead(403).end();return;}
      let size=0;const parts=[];
      for await(const part of req) {size+=part.length;if(size>2*1024*1024){res.writeHead(413).end();return;}parts.push(part);}
      const events=parseHook(Buffer.concat(parts).toString(),account);
      const count=queue.accept(events,tracked);
      if(count)wake();
      res.writeHead(200,{'Content-Type':'application/json'}).end(JSON.stringify({queued:count}));
    }catch(e){res.writeHead(e.message==='account'?403:503).end();}
  });
  server.requestTimeout=15000;server.headersTimeout=12000;
  server.listen(4319,'127.0.0.1',()=>console.log('Receiver ready, indexed rows:',tracked.size));
  if(queue.batch().length||queue.needsAudit())wake();
}
if(process.argv[1]&&import.meta.url===pathToFileURL(process.argv[1]).href)serve().catch(e=>{console.error(e.message);process.exitCode=1;});

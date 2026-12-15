import test from 'node:test';
import assert from 'node:assert/strict';
import {selectAudioOnly, findRecordingDownload, initialRecordingState} from '../src/audio-picker.js';

function fixture({legacy=false, missingAudio=false, selected=[true,true,true]}={}) {
  let clicked=0;
  const leaf=selected.map(checked=>({checked,async isChecked(){return this.checked;},async uncheck(){this.checked=false;},async check(){this.checked=true;},async count(){return 1;}}));
  const boxes={async count(){return leaf.length;},nth(i){return leaf[i];}};
  const row={async waitFor(){if(missingAudio)throw Error('audio missing');},getByRole(){return leaf[1];}};
  const tree={filter(){return this;},first(){return this;},getByRole(role){assert.ok(['treeitem','checkbox'].includes(role));return role==='treeitem'?row:boxes;}};
  const page={locator(){return tree;},getByRole(role){return role==='heading'?{async waitFor(){if(legacy)throw Error('no picker');}}:{async count(){return 1;},async isEnabled(){return true;},async click(){assert.deepEqual(leaf.map(x=>x.checked),[false,true,false]);clicked++;}};}};
  return {page,leaf,get clicked(){return clicked;}};
}
const log={info(){}};
test('clears defaults and downloads only audio',async()=>{const f=fixture();assert.equal(await selectAudioOnly(f.page,log),true);assert.equal(f.clicked,1);});
test('selects audio when nothing is selected',async()=>{const f=fixture({selected:[false,false,false]});await selectAudioOnly(f.page,log);assert.equal(f.clicked,1);});
test('old direct-download player remains supported',async()=>{const f=fixture({legacy:true});assert.equal(await selectAudioOnly(f.page,log),false);assert.equal(f.clicked,0);});
test('never clicks Download when audio is missing',async()=>{const f=fixture({missingAudio:true});await assert.rejects(selectAudioOnly(f.page,log),/audio missing/);assert.equal(f.clicked,0);});

test('old and new recording menus open; player video buttons are ignored',async()=>{
  for (const title of ['More', 'More actions', 'Ещё', 'Дополнительные действия', 'Download Recording 1']) {
    let clicked=false, probes=0;
    const menu={getByRole(role,{name}) {
      assert.equal(role,'button');
      return {async waitFor(){},async isVisible(){return name.test(title)},async click(){clicked=true}};
    },async waitForTimeout(){}};
    const found=await findRecordingDownload(menu, async()=>clicked && ++probes===2 ? 'bulk' : null);
    assert.equal(found,title.startsWith('Download') ? null : 'bulk');
  }
});
test('direct bulk control still takes precedence',async()=>{
  assert.equal(await findRecordingDownload({},async()=>'direct'),'direct');
});

test('retry the empty player only once when a Zoom script lost its connection', async()=>{
  for (const [state, failed, retries] of [['unknown',true,1],['unknown',false,0],
      ['recording_not_found',true,0],['need_password',true,0],['recording',true,0]]) {
    let reloads=0;
    const page={async waitForTimeout(){}};
    await initialRecordingState(page, async()=>({state}), ()=>failed, async()=>{reloads++;});
    assert.equal(reloads,retries);
  }
});
test('resume after a successful retry without starting a second job', async()=>{
  let state='unknown';
  const page={async waitForTimeout(){}};
  const result=await initialRecordingState(page, async()=>({state}), ()=>true, async()=>{state='recording'});
  assert.equal(result.state,'recording');
});

test('a popup that opens on hover still offers the exact file picker', async()=>{
  for (const onHover of [true, false]) {
    let open=false, keys=0;
    const page={
      getByRole() {
        return {
          async waitFor(){},
          async isVisible(){return true;},
          async click(){
            open=onHover;
            throw Object.assign(new Error('pointer intercepted'),{name:'TimeoutError'});
          },
          async press(key){
            assert.equal(key,'Enter');
            keys++;
            open=!open;
          },
        };
      },
      async waitForTimeout(){},
    };
    assert.equal(await findRecordingDownload(page, async()=>open?'bulk':null),'bulk');
    assert.equal(keys,onHover?0:1);
  }
});

test('unrelated menu errors cannot trigger a second action', async()=>{
  const page={getByRole(){return {
    async waitFor(){}, async isVisible(){return true;},
    async click(){throw Error('closed');},
  };}};
  await assert.rejects(findRecordingDownload(page, async()=>null),/closed/);
});

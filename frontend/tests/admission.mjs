// Offline test using mock HTTP responses. No request leaves this process.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import ts from 'typescript';
const src=readFileSync(new URL('../src/widget/clients/api.ts',import.meta.url),'utf8');
const js=ts.transpileModule(src,{compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ES2022}}).outputText;
const {submitTurn}=await import('data:text/javascript;base64,'+Buffer.from(js).toString('base64'));
globalThis.window={setTimeout:f=>f()};
const session={id:'test',csrf:'csrf-test'};
async function submit(code,type='text',secondBusy=false){
  const sent=[];
  globalThis.fetch=async (url,opts)=>{
    sent.push([url,opts.body,opts.headers['Idempotency-Key']]);
    if(sent.length===1||secondBusy){
      return Response.json({code},{status:429,headers:{'Retry-After':'2'}});
    }
    return Response.json({status:'complete',id:'mock'},{headers:{Location:url+'/mock'}});
  };
  const turn=submitTurn(session,'home',{type,text:'synthetic'},'same-key',()=>{});
  if(code==='capacity_busy'&&type==='text'){
    if(secondBusy)await assert.rejects(turn,{code});
    else assert.equal((await turn).id,'mock');
    assert.equal(sent.length,2);
    assert.deepEqual(sent[0],sent[1]);
  }else{
    await assert.rejects(turn,{code});
    assert.equal(sent.length,1);
  }
}
await submit('capacity_busy');
await submit('capacity_busy','text',true);
await submit('rate_limited');
await submit('turn_limit');
await submit('capacity_busy','action');
console.log('5 admission scenarios passed');

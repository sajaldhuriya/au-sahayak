import {chromium} from 'playwright-core';
import assert from 'node:assert/strict';
const base='http://127.0.0.1:5175';
const browser=await chromium.launch({channel:'chrome',args:['--use-fake-device-for-media-stream','--use-fake-ui-for-media-stream']});
try {
 const p=await browser.newPage({viewport:{width:390,height:844}});
 p.setDefaultTimeout(8500);
 const errors=[], starts=[];
 let packets=0;
 p.on('pageerror',e=>errors.push(e.message));
 p.on('websocket', ws => ws.on('framesent', ({payload}) => {
   if(typeof payload!=='string') packets++;
   if(typeof payload==='string' && JSON.parse(payload).type==='start') starts.push(JSON.parse(payload).lang);
 }));
 let language, sent=[], requests=[];
 await p.route('**/v1/**', async route=>{
   const req=route.request(), path=new URL(req.url()).pathname;
   if(path.endsWith('/paint'))return route.fulfill({status:204});
   const body=req.postDataJSON();
   if(path.endsWith('/turns')){
     sent.push([language,body.input.text]);
     const id='t_'+sent.length;
     return route.fulfill({status:202,headers:{Location:path+'/'+id},json:{
      id,status:'complete',question:body.input.text,createdAt:new Date().toISOString(),
      answer:{language,kind:'conversation',text:'Welcome to your bank.',whyThisAnswer:{pageKey:'home',intent:'conversation'},diagnosticTurnCount:0}}});
   }
   language=body.language;
   return route.fulfill({status:201,headers:{'X-CSRF-Token':'test'},json:{id:'abc',language,pageContext:body.pageContext}});
 });
 await p.route('**/voice/synthesize',route=>{requests.push(route.request().postDataJSON());return route.continue()});
 await p.addInitScript(()=>{
   navigator.mediaDevices.getUserMedia = async () => {
     const ctx=new AudioContext();
     const sink=ctx.createMediaStreamDestination();
     const source=ctx.createBufferSource();
     const r=await fetch('/voice/synthesize',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:'I would like to open a savings account.',language:'en'})});
     source.buffer=await ctx.decodeAudioData(await r.arrayBuffer());
     source.connect(sink);
     source.start(ctx.currentTime+.4);
     source.onended=()=>ctx.close();
     return sink.stream;
   };
 });
 await p.addInitScript(() => {
   const Socket=window.WebSocket;
   window.WebSocket=class extends Socket {
     constructor(url,...args) {
       if(!window.mockSpeechLabel || !String(url).endsWith('/voice/stream')) {
         super(url,...args);
         return;
       }
       const ws={readyState:1, close(){this.readyState=3;}, send(frame){
         if(typeof frame!=='string')return;
         const msg=JSON.parse(frame);
         const type=msg.type==='start'?'started':'final';
         queueMicrotask(()=>this.onmessage({data:JSON.stringify({type,id:'test',text:'ATM',language:window.mockSpeechLabel})}));
       }};
       queueMicrotask(()=>ws.onopen());
       return ws;
     }
   };
 });
 await p.goto(base);
 await p.locator('.launcher').click();
 const input=p.locator('#question'), select=p.locator('.language select');
 await select.selectOption('auto');
 for(const [index,text] of ['Open an account','\u092e\u0941\u091d\u0947 \u0916\u093e\u0924\u093e \u0916\u094b\u0932\u0928\u093e \u0939\u0948','account kaise kholna hai'].entries()){
   await input.fill(text);await input.press('Enter');await p.locator('.response').nth(index).waitFor();
 }
 assert.deepEqual(sent.map(x=>x[0]),['en','hi','hinglish']);
 console.log('Typed Auto language passed');
 await select.selectOption('en');
 await p.locator('.voice-play').last().click();
 await p.getByText('Pause',{exact:true}).click();
 await p.getByText('Resume',{exact:true}).click();
 await p.getByText('Stop audio',{exact:true}).click();
 assert.equal(requests[0].language,'hinglish');
 console.log('Playback controls passed');
 await input.fill('Keep this draft');
 await p.locator('.voice-mic').click();
 await p.locator('.voice-stop').waitFor({timeout:4500});
 assert.equal(await input.isVisible(),false);
 const pause=p.getByRole('button',{name:'Pause recording'});
 await p.waitForTimeout(550);
 assert.ok(packets>0);
 await pause.click();
 await p.waitForTimeout(200);
 const atPause=packets;
 const clock=await p.locator('.record-time').innerText();
 await p.waitForTimeout(1150);
 assert.equal(await p.locator('.record-time').innerText(),clock);
 assert.equal(packets,atPause);
 assert.ok(await p.locator('.composer').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
 await p.getByRole('button',{name:'Resume recording'}).click();
 await pause.waitFor();
 await p.waitForTimeout(450);
 assert.ok(packets>atPause);
 await p.getByRole('button',{name:'Discard recording'}).click();
 console.log('Inline waveform, pause, resume and discard passed');
 assert.equal(await input.inputValue(),'Keep this draft');
 await p.locator('.voice-mic').click();
 await p.locator('.voice-stop').waitFor();
 await p.waitForTimeout(2950);
 await p.locator('.voice-pause').click();
 await p.locator('.voice-stop').click();
 await input.waitFor({timeout:25000});
 const draft=await input.inputValue();
 assert.match(draft,/Keep this draft .*account/i);
 assert.equal(sent.length,3);
 console.log('Spoken transcript appended without sending');
 await input.fill('Keep this draft');
 await p.locator('.voice-auto').click();
 await input.press('Enter');
 await p.getByText('Stop audio',{exact:true}).click();
 await p.locator('.voice-auto').click();
 for (const code of ['hi','hinglish','auto']) {
   await select.selectOption(code);
   await p.locator('.voice-mic').click();
   await p.locator('.voice-stop').waitFor();
   await p.getByRole('button',{name:'Discard recording'}).click();
 }
 assert.deepEqual(starts,['en','en','hi','mixed','auto']);
 console.log('Automatic playback and all four speech modes passed');
 await input.fill('Still typed');
 await p.route('**/voice/health',route=>route.fulfill({status:503}));
 await p.locator('.voice-mic').click();
 await p.locator('.voice-note').waitFor();
 await input.press('Enter');
 await p.locator('.response').nth(4).waitFor();
 assert.equal(sent[4][1],'Still typed');
 // Isolate the language handoff using the same neutral transcript for all three labels.
 await p.unroute('**/voice/health');
 await p.locator('.voice-auto').click();
 for(const [label,expected] of [['Hindi','hi'],['Hinglish','hinglish'],['English','en'],['Hindi','en']]){
   await p.evaluate(value=>{window.mockSpeechLabel=value;},label);
   await p.locator('.voice-mic').click();
   await p.locator('.voice-stop').click();
   await p.locator('.voice-note').waitFor();
   assert.equal(await p.locator('.voice-note').innerText(),'Detected '+label);
   if(label==='Hindi' && expected==='en') await input.fill('How do I open an account?');
   const audio=p.waitForRequest(req=>req.url().endsWith('/voice/synthesize') &&
     req.postDataJSON().text==='Welcome to your bank.');
   await input.press('Enter');
   assert.equal((await audio).postDataJSON().language,expected);
   assert.equal(sent.at(-1)[0],expected);
   await p.getByText('Stop audio',{exact:true}).click();
 }
 await select.selectOption('en');
 const replay=p.waitForRequest(req=>req.url().endsWith('/voice/synthesize'));
 await p.locator('.voice-play').nth(5).click();
 assert.equal((await replay).postDataJSON().language,'hi');
 console.log('Speech detection, Auto-speak, edited language and replay passed');
 assert.deepEqual(errors,[]);
 console.log('Mic cancellation and text during outage passed');
 assert.ok(await p.locator('.composer').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
}finally{await browser.close()}

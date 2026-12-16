'use strict'
const vm=require('node:vm'),fs=require('node:fs'),assert=require('node:assert/strict')
const {normalize,ProtocolError}=require('../web/adapter.js')
const read=p=>fs.readFileSync(__dirname+'/'+p,'utf8')
const replay=read('replay.ndjson')
const fixture=replay.trim().split('\n').map(JSON.parse)
const event=(seq,type,actor,payload)=>({seq,run_id:'r1',ts:'2026-12-14T15:00:00Z',type,actor,payload})
const ndjson=events=>events.map(e=>JSON.stringify(e)).join('\n')+'\n'
class El{
 constructor(tag){this.tag=tag;this.children=[];this.dataset={};this.style={setProperty(){}};this.classList={toggle(){},add(){},remove(){}};this.isConnected=true;this.value=''}
 append(...args){for(const child of args){child.parent=this;this.children.push(child)}}
 replaceWith(el){const list=this.parent.children;list[list.indexOf(this)]=el}
 get textContent(){return (this.text||'')+this.children.map(c=>c.textContent).join('')}
 set textContent(s){this.text=s;this.children=[]}
 replaceChildren(){this.children=[]}
 reset(){} setAttribute(){} animate(){} focus(){} showModal(){this.open=true} close(){this.open=false}
}
function mount(demo=false){
 const ids={},pics=Array.from({length:8},()=>new El('img')),calls=[],timings=[],queue=[]
 const document={createElement:t=>new El(t),createTextNode:t=>Object.assign(new El('text'),{text:t}),getElementById:id=>ids[id]??=new El(id),querySelectorAll:s=>s==='#stage img'?pics:[...ids.stage.children,...ids.people.children]}
 const fetch=async(url,opts)=>{
   calls.push([url,opts.method,opts.body&&JSON.parse(opts.body)])
   if(url==='/api/runs')return Response.json({id:'r1'})
   if(opts.method==='POST')return new Response(null,{status:204})
   assert.ok(queue.length,'unexpected GET '+url)
   const item=queue.shift();if(item instanceof Error)throw item;return new Response(item)
 }
 const ctx=vm.createContext({document,fetch,matchMedia:()=>({matches:true}),addEventListener(){},AbortController,TextDecoder,setTimeout,clearTimeout})
 ctx.window=ctx
 const run=s=>vm.runInContext(s,ctx)
 const files=['protocol','panel',...(demo?['jev','demo']:['adapter']),'desk']
 for(const file of files)run(read('../'+(demo?'web/':'dist/')+file+'.js'))
 ctx.wait=ms=>timings.push([ms,run('pose'),ids.visor.dataset.state])
 run('play=async ms=>wait(ms)')
 if(!demo)ids.ticker.value='aster'
 return {ids,calls,timings,queue,run}
}
const lines=ids=>ids.feed.children.map(c=>c.children.map(el=>el.textContent))
const walk=el=>[el,...el.children.flatMap(walk)]
async function replayOnce(){
 const {ids,calls,timings,queue,run}=mount()
 assert.equal(run('typeof JevEngine'),'undefined')
 run("window.records=[{amount:'forged'}]")
 queue.push(ndjson([...fixture.slice(0,2),{...fixture[1],payload:{text:'Duplicate'}},...fixture.slice(2)]))
 await run("ask('')")
 assert.deepEqual(calls[0],['/api/runs','POST',{ticker:'ASTER',goal:'short'}])
 assert(ids.ticker.disabled&&ids.goal.disabled)
 assert.equal(calls[1][0],'/api/runs/r1/events?after=0')
 const transcript=lines(ids)
 assert.equal(transcript.filter(r=>r[0]==='Jev').length,4)
 assert.deepEqual(transcript.filter(r=>r[0]==='Jev').slice(0,3).map(r=>r[1]),['Pass','Fail: wrong_period','Pass'])
 assert.deepEqual(timings.filter(t=>t[1]===4).map(t=>t[2]),['blank','cross','blank','tick'])
 assert.ok(timings.some(t=>t[1]===6))
 assert.ok(timings.every(t=>t[0]>=800))
 assert.equal(new Set(timings.map(t=>t[1]).concat(run('pose'))).size,8)
 assert(!ids.feed.textContent.includes('Duplicate'))
 assert.equal(ids.rounds.value,2)
 assert.equal(ids.model_calls.value,5)
 assert.equal(ids.resume.hidden,true)
 assert.equal(ids.send.disabled,true)
 assert(ids.finalUsage.textContent.includes('1400 input tokens'))
 assert(!ids.finalUsage.textContent.includes('null'))
 assert.equal(ids.runTitle.textContent,'ASTER · short')
 assert.equal(ids.verdict.open,true)
 assert.equal(walk(ids.outlook).filter(el=>el.className==='confidence').length,1)
 assert(ids.outlook.textContent.includes('3/3'))
 assert(ids.outlook.textContent.includes('Research only, not financial advice.'))
 assert(ids.outlook.textContent.includes('Fictional replay.'))
 assert.equal(walk(ids.outlook).filter(el=>el.className==='chip').length,3)
 assert(ids.outlook.textContent.includes('Q2 revenue reached $48 million.'))
 const chips=walk(ids.feed).filter(el=>el.className==='chip')
 assert.equal(chips.length,3)
 chips[0].onclick()
 assert(ids.sourceBody.textContent.includes('Aster Q2'))
 assert(ids.feed.textContent.includes('[E999]'))
 const snapshot=JSON.stringify({transcript,timings})
 await run("ask('A question after termination')")
 assert.equal(calls.length,2)
 ids.people.children[4].onclick()
 assert.equal(ids.codeNote.hidden,false)
 assert.equal(ids.people.children[4].title,'Rule-based code. No AI.')
 return snapshot
}
async function main(){
 for(const f of fs.readdirSync(__dirname+'/../dist'))assert(!/demo|jev\.js|records|Roundtable.html|\.png/.test(f))
 for(const m of read('../dist/index.html').matchAll(/(?:src|href)="([^"]+)"/g))assert(fs.existsSync(__dirname+'/../dist/'+m[1]))
 assert.equal(await replayOnce(),await replayOnce())
 await protocolTests()
 await bookkeepingTests()
 const direct=mount()
 direct.ids.goal.value='long'
 direct.ids.people.children[3].onclick()
 const opened={...fixture[0],payload:{ticker:'ASTER',goal:'long',caps:{calls:9,rounds:4,human:5}}}
 direct.queue.push(ndjson([opened,event(2,'paused','controller',{})]))
 await direct.run("ask('')")
 assert.equal(direct.ids.target.textContent,'Ask Remy')
 assert.equal(direct.ids.model_calls.max,9)
 assert.equal(direct.ids.questions.max,5)
 assert.equal(direct.ids.resume.hidden,false)
 direct.queue.push(ndjson([
   event(3,'resumed','controller',{reason:'user'}),
   event(4,'interjection','user',{text:'What about margins?'}),
   event(5,'model_call','news',{step:'human',purpose:'Route',bundle:[],usage:{model_calls:7,rounds:1,questions:2}}),
   event(6,'answer','news',{text:'That’s Theo’s area.'}),
   event(7,'answer','fundamental',{text:'Margin was 12%.'}),
   event(8,'paused','controller',{})
 ]))
 await direct.run("ask('What about margins?')")
 assert.deepEqual(direct.calls[0],['/api/runs','POST',{ticker:'ASTER',goal:'long'}])
 assert.deepEqual(direct.calls[2],['/api/runs/r1/commands','POST',{command:'ask',target:'news',question:'What about margins?'}])
 assert.equal(direct.calls[3][0],'/api/runs/r1/events?after=2')
 assert.deepEqual(lines(direct.ids).slice(-5,-1),[['Desk','Run resumed.'],['You','What about margins?'],['Remy','That’s Theo’s area.'],['Theo','Margin was 12%.']])
 assert.equal(direct.ids.model_callsCount.textContent,'7/9')
 assert.equal(direct.ids.questionsCount.textContent,'2/5')
 const initial=mount()
 initial.ids.people.children[3].onclick()
 initial.queue.push(ndjson([fixture[0],event(2,'run_failed','controller',{text:'No run'})]))
 await initial.run("ask('Margins?')")
 assert.deepEqual(initial.calls[1],['/api/runs/r1/commands','POST',{command:'ask',target:'news',question:'Margins?'}])
 assert.equal(initial.ids.resume.hidden,true)
 assert.equal(initial.ids.send.disabled,true)
 assert.equal(lines(initial.ids)[0][1],'No run')
 for(const [cap,n] of [['model_calls',9],['questions',5]]){
   await direct.run('display('+JSON.stringify(event(2,'cap_hit','controller',{cap}))+',new AbortController().signal)')
   assert.equal(direct.ids[cap].value,n)
 }
 direct.ids.reset.onclick()
 assert.equal(direct.ids.ticker.disabled,false)
 assert.equal(direct.ids.ticker.value,'')
 await direct.run("ask('')")
 assert.equal(direct.calls.length,4)
 const interrupted=mount()
 interrupted.queue.push(replay)
 interrupted.run("play=async ms=>{if(ms===900)stop()}")
 await interrupted.run("ask('')")
 assert.equal(interrupted.run('source.cursor'),5)
 interrupted.run('play=async()=>{}')
 interrupted.queue.push(replay)
 await interrupted.run('start()')
 assert.equal(interrupted.calls[2][0],'/api/runs/r1/events?after=5')
 assert.equal(lines(interrupted.ids).filter(r=>r[0]==='Jev').length,4)
 const {ids,run}=mount(true)
 await run("ask('Brief the team')")
 const before=ids.outlook.textContent
 assert.equal(walk(ids.outlook).filter(e=>e.tag==='li').length,3)
 await run("start({agent:'Yoko',submission:{...records[0]}})")
 assert.equal(ids.result.textContent,'Pass · user_supplied')
 assert.equal(ids.outlook.textContent,before)
 assert.equal(walk(ids.feed).concat(walk(ids.outlook)).filter(e=>e.className==='chip').length,10)
 assert.equal(ids.outlook.textContent,before)
 assert(!ids.outlook.textContent.includes('untrusted'))
 ids.reset.onclick()
 await run("pick('Jev')")
 assert.deepEqual(lines(ids).filter(r=>r[0]==='Jev').map(r=>r[1]),['Fail: wrong_value','Pass'])
 console.log('PASS · replay twice, 8 scenes, pacing, caps, chips, verdict, direct ask, demo isolation and corrections')
}
main().catch(err=>{console.error(err);process.exitCode=1})
async function protocolTests(){
 const verify=p=>event(2,'verification','controller',p)
 const passed={code:null},bad={code:'wrong_value'}
 const line=event(1,'answer','chief',{text:'Valid'})
 const invalid=[
   null,{...line,type:'typing'},{...line,actor:'user'},{...line,payload:undefined,text:'Flat'},
   {...line,data:{text:'Oops'}},{...line,run_id:''},{...line,ts:42},{...line,seq:0},
   ...['message','answer','report','question','durationMs'].map(k=>({...line,payload:{[k]:'Alias'}})),
   ...['verifier','system','jev','desk','engine','chief'].map(actor=>({...verify({visor:'tick',results:[passed]}),actor})),
   ...[{visor:'tick'}, {visor:'tick',results:[]},{visor:'tick',results:null},{visor:'blank',results:[passed]},
     {visor:'tick',results:[passed,bad,passed]},{visor:'cross',results:[passed]},
     {visor:'tick',results:[{verdict:'Pass'}]},{visor:'tick',results:[{code:null,verdict:'Pass, looks great'}]},
     {visor:'cross',results:[{code:0}]},{visor:'cross',results:[null]},{visor:'tick',results:[{code:''}]}
   ].map(verify)
 ]
 const v=fixture.find(e=>e.type==='verdict').payload
 for(const h of [{direction:'strong buy'},{confidence:'Medium'},{confidence:0.9},{confidence:undefined},{why:null}]){
   invalid.push(event(1,'verdict','chief',{...v,horizons:{...v.horizons,short:{...v.horizons.short,...h}}}))
 }
 for(const proofs of [['Free text','E13','E14'],['E12','E12','E12'],['E12'],[{},null,1]]){
   invalid.push(event(1,'verdict','chief',{...v,proofs}))
 }
 for(const e of invalid){
   assert.throws(()=>normalize(e),ProtocolError)
 }
 for(const raw of [...invalid.filter(Boolean).map(e=>ndjson([e&&e.type==='verification'?fixture[0]:null,e].filter(Boolean))), 'null', '{bad json}',ndjson([{...line,run_id:'wrong'}]),ndjson([line]),ndjson([fixture[0],{...fixture[0],seq:2}]),ndjson([fixture[0],fixture.at(-2)])]){
   const m=mount()
   m.queue.push(raw)
   await m.run("ask('')")
   assert.equal(m.ids.resume.hidden,true,raw)
   assert.equal(m.run('failed'),true,raw)
   assert(m.run('source.cursor')<=1)
   assert.equal(m.ids.visor.dataset.state,'blank')
   assert.deepEqual(lines(m.ids).map(row=>row[0]),['Desk'])
   assert(!m.ids.feed.textContent.includes('looks great'))
   await m.run('start()')
   assert.equal(m.calls.length,2)
 }
 const unknown=mount()
 unknown.queue.push(ndjson([fixture[0],verify({visor:'cross',results:[{code:'future_code'}]}),event(3,'paused','controller',{})]))
 await unknown.run("ask('')")
 assert.deepEqual(lines(unknown.ids)[0].slice(0,2),['Jev','Fail: unknown'])
 const network=mount()
 network.queue.push(new TypeError('disconnected'),replay)
 await network.run("ask('')")
 assert.equal(network.ids.resume.hidden,false)
 await network.ids.resume.onclick()
 assert.equal(network.ids.verdict.open,true)
 const internal=mount()
 internal.run("display=async()=>{throw new TypeError('bug')}")
 internal.queue.push(replay)
 await internal.run("ask('')")
 assert.equal(internal.ids.resume.hidden,true)
 const forged=mount()
 forged.queue.push(ndjson([fixture[0],event(2,'verdict','chief',{...v,origin:'user_supplied'}),fixture.at(-1)]))
 await forged.run("ask('')")
 assert(forged.ids.verdict.hidden&&forged.ids.resume.hidden)
 const checkDisplay=mount()
 await assert.rejects(checkDisplay.run("display("+JSON.stringify({...line,type:'oops'})+",new AbortController().signal)"),{name:'ProtocolError'})
}
async function bookkeepingTests(){
 const protocol=require('../dist/protocol.js')
 const all=[...fixture,event(18,'resumed','controller',{reason:'rate_limited'}),event(19,'run_failed','controller',{}),event(20,'interjection','user',{text:'Question'}),event(21,'paused','controller',{})]
 assert.equal(protocol.types.length,14)
 assert.equal(new Set(all.map(e=>e.type)).size,14)
 for(const e of all){
   normalize(e)
   for(const actor of ['chief','fundamental','technical','news','controller','user','engine']){
     const allowed=['report','answer','model_call'].includes(e.type)?['chief','fundamental','technical','news']:['verdict','question'].includes(e.type)?['chief']:e.type==='interjection'?['user']:['controller']
     if(allowed.includes(actor))normalize({...e,actor})
     else assert.throws(()=>normalize({...e,actor}),ProtocolError)
   }
 }
 const batch=n=>event(2,'fetch_done','controller',{connector:'Prices',status:'ok',entries:Array(n).fill(fixture[1].payload.entries[0])})
 normalize(batch(200))
 assert.throws(()=>normalize(batch(201)),ProtocolError)
 for(const [type,payload] of [
   ['model_call',{...fixture[3].payload,usage:undefined}],['model_call',{...fixture[3].payload,usage:{questions:2}}],
   ['fetch_done',{connector:'Wire',entries:[],status:'empty'}],['run_started',{ticker:'XYZ',goal:'day',caps:{}}],
   ['resumed',{reason:'other'}],['run_finished',{calls:-1}]]){
   assert.throws(()=>normalize(event(2,type,type==='model_call'?'news':'controller',payload)),ProtocolError)
 }
 const m=mount()
 m.queue.push(ndjson([fixture[0],
   event(2,'fetch_done','controller',{connector:'Prices',status:'no_data',entries:[]}),
   event(3,'fetch_done','controller',{connector:'Wire',status:'failed',entries:[]}),
   event(4,'run_finished','controller',{calls:null,tokens_in:null,tokens_out:null,cost_usd:null}),
   event(5,'report','news',{text:'Too late'})]))
 await m.run("ask('')")
 assert.deepEqual(lines(m.ids),[['Desk','Prices: no data.'],['Desk','Wire: failed.']])
 assert.equal(m.ids.finalUsage.textContent,'Run finished')
 assert.equal(m.ids.resume.hidden,true)
 assert.equal(m.run('source.cursor'),4)
 const split=mount()
 split.queue.push(ndjson(fixture.slice(0,-1)),ndjson([fixture.at(-1)]))
 await split.run("ask('')")
 assert.equal(split.calls[2][0],'/api/runs/r1/events?after=16')
 assert.equal(split.ids.resume.hidden,true)
 assert.equal(split.run('source.finished'),true)
}

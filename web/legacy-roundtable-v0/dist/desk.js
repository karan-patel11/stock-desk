const $=x=>document.getElementById(x), shots=document.querySelectorAll('#stage img')
const team={
 Yoko:['Chief','#edc388',39,2,21,37],
 Theo:['Financials','#99d2a8',16,11,17,37],
 Iris:['Markets','#9abfff',70,11,16,36],
 Remy:['News','#ffa377',82,37,17,40],
 Jev:['Auditor','#f8ead1',3,40,18,37]
}
const panels=createPanels(document)
const source=window.deskSource
let started=false,ended=false,paused=false
let target='Yoko', command=null, pending=false, failed=false
const codeNote='Rule-based code. No AI.'
function clearVisor(){ $('visor').dataset.state='blank' }
function show(n){
 if(n===pose)return
 shots[pose].classList.remove('show');shots[n].classList.add('show');pose=n
 if(!matchMedia('(prefers-reduced-motion: reduce)').matches)$('shade').animate?.([{opacity:.34},{opacity:0}],{duration:260})
}
function mark(k){document.querySelectorAll('[data-person]').forEach(el=>{el.classList.toggle('sel',el.dataset.person===k);el.setAttribute('aria-pressed',el.dataset.person===k)})}
let pose=5,session
const frame={Yoko:7,Theo:1,Iris:2,Remy:3,Jev:4}
function focusAgent(agent,type,assign=false){
 clearVisor()
 mark(agent)
 show(type==='Chief'?5:type==='typing'?6:agent==='Yoko'&&assign?0:frame[agent])
 $('phase').textContent=agent+' · '+type
}
function idle(){
 focusAgent('Yoko','Chief')
 if(!source.demo)mark(target)
 $('skip').hidden=true
 $('tip').textContent=failed?'Playback stopped':ended?'Run finished':paused?'Run paused':source.demo?'Select an agent at the table':'Questions go to '+target
}
function stop(){
 const old=session
 session=null
 pending=false
 old?.abort()
 if(!source.demo)$('resume').hidden=!source.id||failed||ended
 idle()
}
function line({agent,text,source:ref,origin},state){
 const row=document.createElement('article')
 row.style.setProperty('--tone',team[agent]?.[1]||'#edd5af')
 if(state)row.dataset.state=state
 if(origin)row.dataset.origin=origin
 if(agent==='You')row.className='me'
 for(const [tag,value] of [['b',agent],['p',text],['em',ref]]){
   if(value)row.append(panels.rich(document.createElement(tag),value))
 }
 const feed=$('feed')
 feed.append(row)
 feed.scrollTop=feed.scrollHeight
}
function play(ms,signal){
 return new Promise(resolve=>{
   if(signal.aborted)return resolve()
   const timer=setTimeout(finish,ms)
   function finish(){clearTimeout(timer);signal.removeEventListener('abort',finish);resolve()}
   signal.addEventListener('abort',finish,{once:true})
 })
}
function reading(text){return Math.min(14000,Math.max(2300,String(text).length*48))}
function nameOf(value){return Object.hasOwn(Protocol.agents,value)?Protocol.agents[value]:value}
async function display(event,signal){
 if(signal.aborted)return
 Protocol.validate(event)
 const {type,actor,payload:e}=event
 const agent=Protocol.agents[actor]
 if(ended)throw new Protocol.ProtocolError('Run already ended')
 Protocol.sequence(event,started)
 if(!source.demo)$('skip').hidden=false
 if(type==='run_started'){
   started=true
   panels.begin(e)
   return
 }
 if(type==='fetch_done'){
   panels.evidence(e.entries)
   if(e.status!=='ok')line({agent:'Desk',text:e.connector+': '+(e.status==='failed'?'failed.':'no data.')})
   return
 }
 if(type==='model_call'){
   panels.meters(e.usage)
   return
 }
 if(type==='resumed'){
   paused=false
   line({agent:'Desk',text:'Run resumed.'})
   return
 }
 if(type==='run_finished'||type==='run_failed'){
   ended=true;paused=false;pending=false
   if(type==='run_finished')panels.finish(e)
   else {failed=true;line({agent:'Desk',text:e.text??'Run failed.'})}
   $('send').disabled=true
   $('question').disabled=true
   return
 }
 if(e.origin==='user_supplied'&&type==='verdict')return
 if(type==='cap_hit')panels.meters({},e.cap)
 if(type==='verification'){
   focusAgent('Jev','checking')
   $('tip').textContent=codeNote
   await play(900,signal)
   if(signal.aborted)return
   $('visor').dataset.state=e.visor
   $('phase').textContent='Jev · '+(e.results.length===1?Protocol.wording(e.results[0].code):'Report checked')
   const routes=new Set()
   for(const r of e.results){
     if(e.origin!=='user_supplied')panels.checked(r)
     const route=nameOf(r.route)
     const failed=r.code!==null
     const wording=Protocol.wording(r.code)
     if(failed&&route)routes.add(route)
     const origin=r.origin??e.origin
     const meta=[r.claim_id,failed&&route?'Returned to '+route:null,origin==='user_supplied'?'user_supplied':null].filter(Boolean).join(' · ')
     line({agent:'Jev',text:wording,source:meta,origin},failed?'cross':'tick')
     if(origin==='user_supplied'&&$('result'))$('result').textContent=wording+' · user_supplied'
   }
   $('tip').textContent=routes.size?'Returned to '+[...routes].join(', '):'Reported to Yoko'
   event.acknowledge?.()
   await play(Math.min(12000,2800+700*e.results.length),signal)
   if(!signal.aborted){focusAgent('Yoko','Chief');$('tip').textContent='Waiting for the next event…'}
   return
 }
 if(type==='verdict'){
   idle()
   panels.verdict(e)
   return
 }
 const text=e.text
 if(type==='paused'||type==='cap_hit'){
   paused=type==='paused'
   idle()
   line({agent:'Desk',text:text??(type==='paused'?'Run paused.':'Limit reached · '+e.cap)})
   return
 }
 if(typeof text!=='string'||!text.trim())throw Error('Missing line text')
 if(type==='interjection'){idle();$('skip').hidden=false;line({agent:'You',text});return}
 if(!Object.hasOwn(team,agent)||agent==='Jev')throw Error('Unknown speaker')
 if(type==='report'&&agent!=='Yoko'){
   focusAgent(agent,'typing')
   $('tip').textContent='Reviewing evidence'
   await play(800,signal)
   if(signal.aborted)return
 }
 focusAgent(agent,'speaking',type==='question')
 $('tip').textContent=team[agent][0]
 line({agent,text,source:e.source})
 event.acknowledge?.()
 await play(reading(text),signal)
}
async function start(input={}){
 if((failed||ended)&&!source.demo)return
 if(source.demo){stop();input.goal=$('goal').value}
 else if(session){pending=true;return}
 paused=false
 const run=session=new AbortController(), {signal}=run
 $('skip').hidden=false
 if(!source.demo)$('resume').hidden=true
 $('tip').textContent='Waiting for the next event…'
 try{
   do{
     pending=false
     const stream=source.demo?source.reply(input):source.events(signal)
     for await(const e of stream){
       if(signal.aborted)return
       if(e.type==='interjection')pending=false
       await display(e,signal)
       e.acknowledge?.()
       if(signal.aborted)return
       if(ended)pending=false
     }
   }while(pending&&!signal.aborted)
 }catch(err){
   if(!signal.aborted){
     failed=!(err instanceof Protocol.NetworkError)
     if(!failed)pending=true
     else {pending=false;$('send').disabled=true}
     line({agent:'Desk',text:'Playback stopped. '+err.message})
   }
 }finally{
   if(session===run){
     session=null;run.abort();idle()
     if(!source.demo)$('resume').hidden=failed||ended||(!pending&&!paused)||!source.id
   }
 }
}
function select(agent){
 target=agent
 $('target').textContent='Ask '+agent
 $('question').placeholder=source.id?'Ask '+agent+'…':'Optional question…'
 $('question').setAttribute('aria-label','Question for '+agent)
 if(!session){mark(agent);$('tip').textContent='Questions go to '+agent}
}
function pick(agent){
 $('codeNote').hidden=agent!=='Jev'
 if(source.demo)return start({agent,question:''})
 if(agent==='Jev')return
 select(agent)
 $('question').focus()
}
for(const [k,[role,color,x,y,w,h]] of Object.entries(team)){
 for(const isHit of [true,false]){
 const btn=document.createElement('button');btn.dataset.person=k;btn.style.setProperty('--tone',color);btn.setAttribute('aria-label',k+' · '+role);btn.onclick=()=>pick(k)
 if(k==='Jev'){btn.title=codeNote;btn.setAttribute('aria-description',codeNote)}
 if(isHit){btn.className='hit';Object.assign(btn.style,{left:x+'%',top:y+'%',width:w+'%',height:h+'%'});btn.innerHTML='<span>'+k+'</span>';$('stage').append(btn)}
 else{btn.innerHTML='<b><i></i>'+k+'</b><span>'+role+'</span>';$('people').append(btn)}
 }}
$('skip').onclick=stop
async function ask(question){
 if(source.demo)return start({question,agent:'Yoko'})
 if(command||ended)return
 const ticker=$('ticker').value.trim().toUpperCase(), goal=$('goal').value
 if(!source.id&&!ticker){$('ticker').focus();return}
 if(source.id&&!question.trim())return
 if(failed){line({agent:'Desk',text:'Start a new session to continue.'});return}
 const task=command=new AbortController()
 $('send').disabled=true
 lockSetup(true)
 try{
   await source.send({agent:target,question,ticker,goal,signal:task.signal})
   if(task.signal.aborted)return
   if($('question').value.trim()===question)$('question').value=''
   if(!failed&&!ended)return start()
 }catch(error){
   if(!task.signal.aborted){
     if(error instanceof Protocol.ProtocolError)failed=true
     line({agent:'Desk',text:'Could not start or send. '+error.message})
   }
 }finally{
   if(command===task){
     command=null
     $('send').disabled=failed||ended
     lockSetup(Boolean(source.id))
     if(source.id&&!session&&!failed&&!source.cursor)$('resume').hidden=false
   }
 }
}
$('ask').onsubmit=e=>{
 e.preventDefault()
 const question=$('question').value.trim()
 if(source.demo)$('question').value=''
 ask(question||(source.demo?'Brief the team':''))
}
if(source.demo){
 for(const question of ['Brief the team','Recheck with Jev','What’s proven?']){
   const b=document.createElement('button')
   b.textContent=question;b.onclick=()=>ask(question)
   $('hints').append(b)
 }
}else $('resume').onclick=()=>start()
function lockSetup(locked){
 $('ticker').disabled=locked
 $('goal').disabled=locked
 $('question').required=Boolean(source.id)
 $('question').placeholder=source.id?'Ask '+target+'…':'Optional question…'
 $('send').textContent=source.id?'Send':'Start'
}
function reset(){
 command?.abort();command=null
 failed=false;ended=false;started=false;paused=false
 $('question').disabled=false
 source.reset?.()
 $('ticker').value=source.demo?'ASTER':''; $('goal').value='short'
 $('send').disabled=false;lockSetup(false)
 stop()
 panels.reset()
 $('codeNote').hidden=true
 $('question').value='';$('feed').replaceChildren()
 if(source.demo){
   $('claim').reset();$('result').textContent=''
   line({agent:'Yoko',text:'The stock rose 6% after earnings. What can we verify?',source:'Fictional case · Q2 earnings'})
 }else select('Yoko')
}
if(source.demo)$('claim').onsubmit=e=>{
 e.preventDefault()
 const submission={...Object.fromEntries(new FormData(e.target)),origin:'user_supplied',submittedBy:'Yoko'}
 $('result').textContent=''
 line({agent:'You',text:Object.values(submission).join(' · '),origin:'user_supplied'})
 start({agent:'Yoko',submission})
 $('stage').scrollIntoView({block:'nearest'})
}
$('reset').onclick=reset
window.addEventListener('pagehide',()=>{command?.abort();stop()})
reset()

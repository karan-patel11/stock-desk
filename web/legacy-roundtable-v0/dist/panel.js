'use strict';
function createPanels(doc){
 const get=id=>doc.getElementById(id)
 const entries=new Map(), unresolved=new Map()
 let limits=Protocol.limits
 function node(tag,text,cls){
   const el=doc.createElement(tag)
   if(cls)el.className=cls
   if(text!=null)el.textContent=String(text)
   return el
 }
 function chip(id){
   const button=node('button','['+id+']','chip')
   button.type='button'
   button.onclick=()=>{
     const entry=entries.get(id)
     get('sourceName').textContent='Evidence · '+id
     const fields=get('sourceBody')
     fields.replaceChildren()
     for(const [label,value] of [['Fact',entry.fact],['Source',entry.source],['Tier',entry.source_tier],['Locator',entry.locator],['URL',entry.url],['Period',entry.period],['Check result',entry.check_result??'No result reported']]){
       if(value!=null)fields.append(node('dt',label),node('dd',value))
     }
     if(!get('sourceDialog').open)get('sourceDialog').showModal()
   }
   return button
 }
 function rich(el,value){
   for(const part of String(value).split(/(\[E\d+\])/g)){
     if(!part)continue
     if(!/^\[E\d+\]$/.test(part)){el.append(doc.createTextNode(part));continue}
     const id=part.slice(1,-1)
     if(entries.has(id))el.append(chip(id))
     else{
       const text=doc.createTextNode(part)
       if(!unresolved.has(id))unresolved.set(id,[])
       unresolved.get(id).push(text)
       el.append(text)
     }
   }
   return el
 }
 function evidence(bundle){
   if(!bundle)return
   for(const row of bundle){
     const id=row.id
     if(row.origin==='user_supplied')continue
     entries.set(id,{...row})
     for(const text of unresolved.get(id)??[])if(text.isConnected)text.replaceWith(chip(id))
     unresolved.delete(id)
   }
 }
 function checked(result){
   if(result.origin==='user_supplied')return
   const id=result.evidence_id??result.claim_id?.replace(/^\[(E\d+)\]$/,'$1')
   if(entries.has(id))entries.get(id).check_result=Protocol.wording(result.code)
 }
 function begin({ticker,goal,caps}){
   get('runTitle').textContent=ticker+' · '+goal
   get('ticker').value=ticker
   get('goal').value=goal
   limits={model_calls:caps.calls,rounds:caps.rounds,questions:caps.human}
   meters({model_calls:0,rounds:0,questions:0})
 }
 function finish(p){
   if(p.calls!==null)meters({model_calls:p.calls})
   const fields=[['calls','calls'],['tokens_in','input tokens'],['tokens_out','output tokens'],['cost_usd','USD']]
   const summary=fields.filter(([k])=>p[k]!==null).map(([k,label])=>p[k]+' '+label)
   get('finalUsage').textContent=['Run finished',...summary].join(' · ')
   get('finalUsage').hidden=false
 }
 function meters(usage={},cap){
   for(const [key,max] of Object.entries(limits)){
     const n=key===cap?max:usage[key]
     if(!Number.isInteger(n)||n<0)continue
     get(key).max=Math.max(1,max)
     get(key).value=Math.min(n,max)
     get(key+'Count').textContent=n+'/'+max
   }
 }
 function verdict(v){
   if(v.origin==='user_supplied')return
   const facts=v.proofs.map(id=>{
     const entry=entries.get(id)
     if(!entry?.fact)throw new Protocol.ProtocolError('Missing proof fact for '+id)
     return entry
   })
   const panel=get('verdict'),body=get('outlook')
   body.replaceChildren()
   const add=(label,value)=>{
     if(value==null||value==='')return
     body.append(node('h3',label),rich(node('p'),value))
   }
   const ordered=[v.headline_horizon,...Protocol.goals.filter(g=>g!==v.headline_horizon)]
   for(const goal of ordered){
     const h=v.horizons[goal]
     const box=node('section',null,goal===v.headline_horizon?'horizon headline':'horizon')
     box.append(node('strong',goal+' · '+h.direction))
     if(h.confidence)box.append(node('span',h.confidence+' confidence','confidence'))
     box.append(rich(node('p'),h.why))
     body.append(box)
   }
   const proofs=node('ol')
   for(const entry of facts){
     const li=node('li')
     li.append(chip(entry.id),doc.createTextNode(' '+entry.fact))
     proofs.append(li)
   }
   body.append(node('h3','Proofs'),proofs)
   add('What flips the outlook',v.what_flips)
   add('Disagreement',v.disagreement)
   const counts=v.citations
   if(counts?.verified!=null&&counts?.total!=null)add('Verified citations',counts.verified+'/'+counts.total)
   if(v.confidence_trace!=null){
     const details=node('details')
     details.append(node('summary','Why this confidence?'))
     const trace=v.confidence_trace
     details.append(rich(node('pre'),typeof trace==='string'?trace:JSON.stringify(trace,null,2)))
     body.append(details)
   }
   body.append(node('p','Research only, not financial advice.','disclaimer'))
   if(v.disclaimer)body.append(rich(node('p',null,'disclaimer'),v.disclaimer))
   panel.hidden=false;panel.open=true
   panel.scrollIntoView?.({block:'nearest'})
 }
 function reset(){
   entries.clear();unresolved.clear()
   limits=Protocol.limits
   get('runTitle').textContent='Research desk'
   get('finalUsage').hidden=true
   get('finalUsage').textContent=''
   meters({model_calls:0,rounds:0,questions:0})
   get('verdict').hidden=true;get('verdict').open=false
   get('outlook').replaceChildren()
   if(get('sourceDialog').open)get('sourceDialog').close()
 }
 return {begin,finish,checked,rich,evidence,meters,verdict,reset}
}

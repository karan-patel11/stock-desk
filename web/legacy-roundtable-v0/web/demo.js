'use strict';
const records = [
 {id:'E1',owner:'Theo',company:'Aster',period:'2026 Q2',metric:'Revenue',unit:'USD millions',amount:'48',citation:'Q2-26/p4'},
 {id:'E2',owner:'Iris',company:'Aster',period:'2026-07-23',metric:'Daily return',unit:'%',amount:'6',citation:'Close/0723'},
 {id:'E3',owner:'Remy',company:'Aster',period:'2026-07-23',metric:'Release time',unit:'HHMM ET',amount:'0800',citation:'Wire/0723'}
].map(Object.freeze);
const check=JevEngine.registry(records)
const claims=records.map(row=>({...row,submittedBy:row.owner}))
const findings=['Q2 revenue was $48 million. [E1]','Aster closed up 6% on July 23. [E2]','The release went out at 8 a.m. Eastern. [E3]']
const report=(agent,text)=>({type:'report',agent,text})
const question=text=>({type:'question',agent:'Yoko',text})
function audit(items){
 const {visor,results}=JevEngine.report(check,items)
 return {type:'verification',visor,results}
}
const bundle=records.map((r,i)=>({id:r.id,fact:findings[i].split(' [')[0],source:r.citation,period:r.period,source_tier:'Sample primary record',value:r.amount,unit:r.unit,locator:r.citation,url:null,derived_from:[]}))
function* script({agent,question:prompt='',submission,goal='short'}){
   if(submission){
     yield question('Jev, check this user submission separately.')
     yield audit([{...submission,id:'E1',submittedBy:'Yoko',origin:'user_supplied'}])
     return
   }
   if(prompt)yield {type:'interjection',agent:'You',text:prompt}
   if(agent==='Jev'||/audit|recheck|jev|correct/i.test(prompt)){
     yield {...question('Jev, check Theo’s draft against the Q2 filing.')}
     yield report('Theo','My draft lists $42 million in Q2 revenue. [E1]')
     yield audit([{...claims[0],amount:'42'}])
     yield report('Theo','I copied the prior quarter. The Q2 row shows $48 million. [E1]')
     yield question('Jev, recheck the corrected figure.')
     yield audit([claims[0]])
     return
   }
   if(/buy|sell|invest|short/i.test(prompt)){yield report('Yoko','We can check the evidence. We don’t make trading recommendations.');return}
   const i=agent!=='Yoko'?records.findIndex(r=>r.owner===agent):/theo|quarter|revenue|earnings|ledger|financial/i.test(prompt)?0:/iris|chart|price|market|stock/i.test(prompt)?1:/remy|news|headline|filing/i.test(prompt)?2:-1
   if(i>=0){
     yield {...report(records[i].owner,findings[i])}
     yield audit([claims[i]])
     return
   }
   if(!prompt){yield report('Yoko','Theo has the ledger, Iris has the chart and Remy has the release. Jev checks the findings.');return}
   yield {...question('Theo, Iris, Remy. Present the figures for a single report.')}
   for(let i=0;i<3;i++)yield report(records[i].owner,findings[i])
   const checked=audit(claims)
   yield checked
   if(checked.visor==='tick')yield {type:'verdict',
     headline_horizon:goal,
     horizons:{
       short:{direction:'neutral',confidence:'low',why:'One trading session cannot establish a trend.'},
       medium:{direction:'not enough evidence',confidence:null,why:'The filing contains no next-quarter guidance.'},
       long:{direction:'not enough evidence',confidence:null,why:'No multi-year results are available.'}
     },
     proofs:records.map(row=>row.id),what_flips:'A revised filing or a correction to the close.',
     disagreement:'The timing suggests a link. The chart cannot establish the cause.',
     confidence_trace:['Only one session is available.','The sample contains no forward guidance.'],
     citations:{verified:3,total:3},disclaimer:'Fictional case for demonstration only.'}
}
let demoSeq=0
window.deskSource={
 demo:true,
 reset(){demoSeq=0},
 async *reply(input){
   if(!demoSeq){
     yield {seq:++demoSeq,run_id:'aster-demo',ts:new Date().toISOString(),type:'run_started',actor:'controller',payload:{ticker:'ASTER',goal:input.goal,caps:{calls:14,rounds:2,human:3}}}
   }
   if(!input.submission)yield {seq:++demoSeq,run_id:'aster-demo',ts:new Date().toISOString(),type:'fetch_done',actor:'controller',payload:{connector:'Sample records',status:'ok',entries:bundle}}
   for(const {type,agent,...payload} of script(input)){
     const actor=type==='verification'?'controller':type==='verdict'?'chief':type==='interjection'?'user':Protocol.names[agent]
     yield {seq:++demoSeq,run_id:'aster-demo',ts:new Date().toISOString(),type,actor,payload}
   }
 }
}

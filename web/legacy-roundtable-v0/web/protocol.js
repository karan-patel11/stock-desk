'use strict';
// Shared wire validation. The engine alone decides the facts and confidence.
(function(root){
  class ProtocolError extends Error {
    constructor(message){super(message);this.name='ProtocolError'}
  }
  class NetworkError extends Error {
    constructor(message){super(message);this.name='NetworkError'}
  }
  const reasons=Object.freeze(['missing_id','out_of_bundle','wrong_value','wrong_unit','wrong_fact','wrong_period','uncited_number','advice'])
  const agents=Object.freeze({fundamental:'Theo',technical:'Iris',news:'Remy',chief:'Yoko'})
  const names=Object.freeze(Object.fromEntries(Object.entries(agents).map(([id,name])=>[name,id])))
  const goals=Object.freeze(['short','medium','long'])
  const limits=Object.freeze({model_calls:14,rounds:2,questions:3})
  const speakers=Object.keys(agents)
  const roles={
    report:speakers,answer:speakers,question:['chief'],interjection:['user'],
    verification:['controller'],paused:['controller'],cap_hit:['controller'],
    run_failed:['controller'],verdict:['chief'],
    run_started:['controller'],fetch_done:['controller'],model_call:speakers,
    resumed:['controller'],run_finished:['controller']
  }
  const schema={
    report:['text','source'],answer:['text','source'],question:['text','source'],
    interjection:['text'],paused:['text'],run_failed:['text'],cap_hit:['cap','text'],
    verification:['visor','results','origin'],
    run_started:['ticker','goal','caps'],fetch_done:['connector','status','entries'],
    model_call:['step','bundle','purpose','usage'],resumed:['reason'],
    run_finished:['calls','tokens_in','tokens_out','cost_usd'],
    verdict:['origin','headline_horizon','horizons','proofs','what_flips','disagreement','citations','confidence_trace','disclaimer']
  }
  const types=Object.freeze(Object.keys(roles))
  const str=v=>typeof v==='string'&&v.trim().length>0
  const object=v=>v!==null&&typeof v==='object'&&!Array.isArray(v)
  const evidenceId=v=>typeof v==='string'&&/^E\d+$/.test(v)
  function check(ok,message){if(!ok)throw new ProtocolError(message)}
  function fields(obj,allowed,label){
    check(object(obj)&&Object.keys(obj).every(k=>allowed.includes(k)),'Invalid '+label+' fields')
  }
  function failure(code){return 'Fail: '+(reasons.includes(code)?code:'unknown')}
  function wording(code){
    check(code===null||(str(code)&&/^[a-z][a-z0-9_]*$/.test(code)),'Invalid claim code')
    return code===null?'Pass':failure(code)
  }
  function verification(p){
    check(['tick','cross'].includes(p.visor),'Invalid report visor')
    check(Array.isArray(p.results)&&p.results.length>0,'Missing verification results')
    let failing=false
    for(const r of p.results){
      fields(r,['code','evidence_id','claim_id','route','reportTo','submittedBy','verdict','visor','origin'],'claim result')
      check(Object.hasOwn(r,'code'),'Missing claim code')
      if(Object.hasOwn(r,'evidence_id'))check(evidenceId(r.evidence_id),'Invalid evidence ID')
      const line=wording(r.code)
      if(Object.hasOwn(r,'verdict'))check(r.verdict===line,'Unexpected Jev wording')
      if(Object.hasOwn(r,'visor'))check(r.visor===(r.code===null?'tick':'cross'),'Invalid claim visor')
      if(Object.hasOwn(r,'claim_id'))check(str(r.claim_id)&&/^(?:[\w.-]+|\[E\d+\])$/.test(r.claim_id),'Invalid claim ID')
      for(const key of ['route','reportTo','submittedBy']){
        if(Object.hasOwn(r,key))check(str(r[key])&&(Object.hasOwn(names,r[key])||Object.hasOwn(agents,r[key])),'Invalid routing role')
      }
      if(Object.hasOwn(r,'origin'))check(['agent','user_supplied'].includes(r.origin),'Invalid claim origin')
      if(r.code!==null)failing=true
    }
    check(p.visor===(failing?'cross':'tick'),'Report visor disagrees with claim codes')
  }
  function verdict(v){
    check(goals.includes(v.headline_horizon),'Invalid headline horizon')
    fields(v.horizons,goals,'horizons')
    for(const goal of goals){
      const h=v.horizons[goal]
      fields(h,['direction','confidence','why'],'horizon')
      check(['bullish','bearish','neutral','not enough evidence'].includes(h.direction),'Invalid direction')
      check(['high','medium','low','',null].includes(h.confidence),'Invalid confidence')
      check(str(h.why),'Missing horizon explanation')
    }
    check(Array.isArray(v.proofs)&&v.proofs.length===3&&new Set(v.proofs).size===3&&v.proofs.every(evidenceId),'Expected three distinct evidence IDs')
    fields(v.citations,['verified','total'],'citations')
    const {verified,total}=v.citations
    check(Number.isSafeInteger(verified)&&Number.isSafeInteger(total)&&verified>=0&&verified<=total,'Invalid citation counts')
    for(const k of ['what_flips','disagreement','disclaimer'])if(v[k]!=null)check(typeof v[k]==='string','Invalid '+k)
  }
  function validate(e,runId){
    fields(e,['seq','run_id','ts','type','actor','payload'],'event envelope')
    check(Number.isSafeInteger(e.seq)&&e.seq>0,'Invalid sequence')
    check(str(e.run_id)&&(runId===undefined||e.run_id===runId),'Invalid run ID')
    check(str(e.ts)&&/^\d{4}-\d\d-\d\dT.*(?:Z|[+-]\d\d:\d\d)$/.test(e.ts)&&Number.isFinite(Date.parse(e.ts)),'Invalid event timestamp')
    const {type,actor,payload:p}=e
    check(types.includes(type),'Unknown event type')
    check(roles[type].includes(actor),'Unknown or invalid actor')
    fields(p,schema[type],'payload')
    if(p.origin!==undefined)check(['agent','user_supplied'].includes(p.origin),'Invalid origin')
    if(['report','answer','question','interjection'].includes(type)||Object.hasOwn(p,'text'))check(str(p.text),'Invalid line text')
    if(Object.hasOwn(p,'source'))check(str(p.source),'Invalid source')
    if(type==='verification')verification(p)
    if(type==='verdict')verdict(p)
    if(type==='cap_hit')check(str(p.cap)&&Object.hasOwn(limits,p.cap),'Unknown cap')
    if(type==='run_started'){
      check(str(p.ticker)&&goals.includes(p.goal),'Invalid ticker or goal')
      const keys=['calls','rounds','human']
      fields(p.caps,keys,'caps')
      for(const key of keys)check(Number.isSafeInteger(p.caps[key])&&p.caps[key]>=0,'Invalid cap')
    }
    if(type==='model_call'){
      check(['round1','repair','round2','verdict','human'].includes(p.step),'Invalid model step')
      check(Array.isArray(p.bundle)&&p.bundle.every(evidenceId)&&str(p.purpose),'Invalid bundle or purpose')
      fields(p.usage,Object.keys(limits),'usage')
      for(const key of Object.keys(limits))check(Number.isSafeInteger(p.usage[key])&&p.usage[key]>=0,'Invalid usage count')
    }
    if(type==='fetch_done'){
      check(str(p.connector)&&['ok','no_data','failed'].includes(p.status),'Invalid fetch status')
      check(Array.isArray(p.entries)&&p.entries.length<=200,'Invalid evidence batch')
      for(const item of p.entries){
        fields(item,['id','fact','value','unit','period','source','source_tier','locator','url','derived_from'],'evidence')
        check(evidenceId(item.id)&&str(item.fact)&&str(item.source),'Invalid evidence record')
        for(const key of ['unit','period','locator','url'])if(item[key]!=null)check(typeof item[key]==='string','Invalid evidence '+key)
        if(item.source_tier!=null)check(str(item.source_tier)||Number.isInteger(item.source_tier),'Invalid source tier')
        if(item.derived_from!=null)check(Array.isArray(item.derived_from)&&item.derived_from.every(evidenceId),'Invalid evidence lineage')
      }
    }
    if(type==='resumed')check(['user','rate_limited'].includes(p.reason),'Invalid resume reason')
    if(type==='run_finished'){
      for(const key of schema.run_finished){
        const n=p[key]
        check(n===null||((key==='cost_usd'?Number.isFinite(n):Number.isSafeInteger(n))&&n>=0),'Invalid final usage')
      }
    }
    return e
  }
  function sequence(e,started){
    check((e.type==='run_started')===!started,started?'Unexpected second run_started':'Expected run_started first')
  }
  const api=Object.freeze({ProtocolError,NetworkError,agents,names,goals,limits,reasons,types,failure,wording,validate,sequence})
  if(typeof module!=='undefined')module.exports=api
  else Object.defineProperty(root,'Protocol',{value:api})
})(globalThis)

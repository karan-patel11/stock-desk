'use strict';
(function(root){
 const protocol=typeof module!=='undefined'?require('./protocol.js'):root.Protocol
 const {ProtocolError,NetworkError,names,goals,validate}=protocol
 // Only errors at the fetch/stream boundary can enable Resume.
 async function transport(fn){
   try{return await fn()}
   catch(error){
     if(error.name==='AbortError')throw error
     throw new NetworkError('Connection interrupted.')
   }
 }
 function parse(line){
   try{return JSON.parse(line)}
   catch{throw new ProtocolError('Invalid NDJSON event')}
 }
 async function* read(response){
   if(!response.body)return
   const reader=response.body.getReader(),decoder=new TextDecoder('utf-8',{fatal:true})
   let buffer=''
   try{
     while(true){
       const {value,done}=await transport(()=>reader.read())
       try{buffer+=decoder.decode(value,{stream:!done})}
       catch{throw new ProtocolError('Invalid UTF-8 in event log')}
       const lines=buffer.split('\n')
       buffer=done?'':lines.pop()
       if(buffer.length>1048576)throw new ProtocolError('Oversized event')
       for(const line of lines){
         if(line.length>1048576)throw new ProtocolError('Oversized event')
         if(line.trim())yield parse(line)
       }
       if(done)return
     }
   }finally{await reader.cancel().catch(()=>{})}
 }
 const sleep=signal=>new Promise(resolve=>{
   const timer=setTimeout(finish,900)
   function finish(){clearTimeout(timer);signal.removeEventListener('abort',finish);resolve()}
   signal.addEventListener('abort',finish,{once:true})
 })
 function connect(request=(...args)=>fetch(...args)){
   let id=null,seq=0,generation=0,creating=null,blocked=false,finished=false
   async function call(path,body,signal){
     const method=body===undefined?'GET':'POST'
     const response=await transport(()=>request('/api/runs'+path,{method,signal,mode:'same-origin',redirect:'error',cache:'no-store',
       headers:method==='GET'?{Accept:'application/x-ndjson'}:{'Content-Type':'application/json'},
       body:method==='POST'?JSON.stringify(body):undefined}))
     if(!response.ok){
       const ErrorType=response.status>=500?NetworkError:ProtocolError
       throw new ErrorType('Run request failed ('+response.status+')')
     }
     return response
   }
   async function create(ticker,goal,signal){
     const version=generation
     if(typeof ticker!=='string'||!ticker.trim()||!goals.includes(goal))throw new ProtocolError('Choose a ticker and horizon.')
     const response=await call('',{ticker:ticker.trim().toUpperCase(),goal},signal)
     let payload
     try{payload=await response.json()}catch{throw new ProtocolError('Invalid run response')}
     if(signal.aborted||version!==generation)return
     const key=payload?.run_id??payload?.id
     if(typeof key!=='string'||!key.trim()||/^\.{1,2}$/.test(key))throw new ProtocolError('Invalid run ID')
     id=key
   }
   async function send({agent,question='',ticker,goal,signal}){
     if(blocked||finished)throw new ProtocolError('Start a new session.')
     if(typeof agent!=='string'||!Object.hasOwn(names,agent))throw new ProtocolError('Unknown target')
     const version=generation
     if(!id){
       const task=creating??=create(ticker,goal,signal)
       try{await task}finally{if(creating===task)creating=null}
     }
     if(!signal.aborted&&generation===version&&question.trim()){
       await call('/'+encodeURIComponent(id)+'/commands',{command:'ask',target:names[agent],question:question.trim()},signal)
     }
   }
   async function* events(signal){
     const version=generation
     if(blocked||finished)throw new ProtocolError('Start a new session.')
     try{
       while(id&&!signal.aborted&&generation===version){
         const response=await call('/'+encodeURIComponent(id)+'/events?after='+seq,undefined,signal)
         let paused=false
         for await(const raw of read(response)){
           if(signal.aborted||version!==generation)return
           if(raw?.run_id!==id)throw new ProtocolError('Mismatched run ID')
           if(Number.isSafeInteger(raw.seq)&&raw.seq>0&&raw.seq<=seq)continue
           const event=validate(raw,id)
           protocol.sequence(event,seq>0)
           // The screen commits after rendering. An interrupted pre-roll remains unseen.
           const commit=()=>{if(generation===version&&!signal.aborted)seq=Math.max(seq,event.seq)}
           Object.defineProperty(event,'acknowledge',{value:commit})
           yield event
           commit()
           if(version!==generation||signal.aborted)return
           paused=event.type==='paused'
           if(event.type==='run_failed'||event.type==='run_finished'){finished=true;return}
         }
         if(paused||signal.aborted)return
         await sleep(signal)
       }
     }catch(error){
       if(error instanceof ProtocolError&&version===generation)blocked=true
       throw error
     }
   }
   return {send,events,get cursor(){return seq},get id(){return id},get finished(){return finished},reset(){generation++;id=null;seq=0;creating=null;blocked=false;finished=false}}
 }
 if(typeof module!=='undefined')module.exports={connect,normalize:validate,ProtocolError,NetworkError}
 else root.deskSource=connect()
})(globalThis)

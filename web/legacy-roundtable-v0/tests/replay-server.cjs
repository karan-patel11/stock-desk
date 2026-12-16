'use strict'
// Local production UI review only. No verifier, real quotes or network services.
const http=require('node:http'),fs=require('node:fs'),path=require('node:path')
const {randomUUID}=require('node:crypto')
const {goals,agents,validate}=require('../web/protocol.js')
const dist=path.resolve(__dirname,'../dist')
const fixture=fs.readFileSync(path.join(__dirname,'replay.ndjson'),'utf8').trim().split('\n').map(s=>validate(JSON.parse(s)))
const files=new Set(['index.html','adapter.js','desk.js','panel.js','protocol.js','desk.css','speakers.webp','meeting.webp'])
const runs=new Map()
function createServer(){
 return http.createServer(async(req,res)=>{
   function send(status,data,type='application/json'){
     res.writeHead(status,{'Content-Type':type,'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})
     res.end(type==='application/json'?JSON.stringify(data):data)
   }
   try{
     const {pathname,searchParams}=new URL(req.url,'http://localhost')
     if(req.method==='GET'&&(pathname==='/'||files.has(pathname.slice(1)))){
       const name=pathname.slice(1)||'index.html'
       const mime={'.html':'text/html','.js':'text/javascript','.webp':'image/webp','.css':'text/css'}[path.extname(name)]
       return send(200,fs.readFileSync(path.join(dist,name)),mime)
     }
     let body
     if(req.method==='POST'){
       if(!req.headers['content-type']?.startsWith('application/json'))return send(415,{})
       let raw=''
       req.setEncoding('utf8')
       for await(const chunk of req){raw+=chunk;if(raw.length>4096)return send(413,{})}
       body=JSON.parse(raw)
     }
     if(pathname==='/api/runs'&&req.method==='POST'){
       if(body.ticker!=='ASTER'||!goals.includes(body.goal)||Object.keys(body).length!==2)return send(400,{error:'Fixture requires ASTER'})
       const run_id=randomUUID()
       const log=fixture.slice(0,-1).map(e=>{
         const payload={...e.payload}
         if(e.type==='run_started')payload.goal=body.goal
         if(e.type==='verdict')payload.headline_horizon=body.goal
         return validate({...e,run_id,payload})
       })
       log.push(validate({...fixture.at(-1),run_id,type:'paused',payload:{text:'Fixture paused for a follow-up question.'}}))
       runs.set(run_id,log)
       return send(201,{run_id})
     }
     const match=pathname.match(/^\/api\/runs\/([^/]+)\/(commands|events)$/)
     const log=match&&runs.get(match[1])
     if(!log)return send(404,{})
     if(match[2]==='events'&&req.method==='GET'){
       const after=Number(searchParams.get('after'))
       return send(200,log.filter(e=>e.seq>after).map(e=>JSON.stringify(e)+'\n').join(''),'application/x-ndjson')
     }
     if(match[2]==='commands'&&req.method==='POST'){
       if(body.command!=='ask'||!Object.hasOwn(agents,body.target)||typeof body.question!=='string'||!body.question.trim())return send(400,{})
       const append=(type,actor,payload)=>log.push(validate({seq:log.length+1,run_id:match[1],ts:new Date().toISOString(),type,actor,payload}))
       if(log.at(-1).type==='run_finished')return send(409,{})
       append('resumed','controller',{reason:'user'})
       append('interjection','user',{text:body.question})
       append('model_call',body.target,{step:'human',bundle:['E12'],purpose:'Answer follow-up',usage:{model_calls:6,rounds:2,questions:1}})
       let calls=6
       if(body.target==='news'&&/margin/i.test(body.question)){
         append('answer','news',{text:'That’s Theo’s area.'})
         append('model_call','fundamental',{step:'human',bundle:['E12'],purpose:'Review the filing',usage:{model_calls:++calls,rounds:2,questions:1}})
         append('answer','fundamental',{text:'The sample gives revenue but no costs, so I can’t determine margins.'})
       }else append('answer',body.target,{text:'This fixture only demonstrates the conversation flow.'})
       append('run_finished','controller',{calls,tokens_in:null,tokens_out:null,cost_usd:null})
       return send(202,{})
     }
     send(405,{})
   }catch{send(400,{error:'Invalid fixture request'})}
 })
}
module.exports=createServer
if(require.main===module)createServer().listen(8765,'127.0.0.1',()=>console.log('Open http://127.0.0.1:8765 and enter ASTER. Fictional replay only.'))

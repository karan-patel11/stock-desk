'use strict'
const assert=require('node:assert/strict')
const {once}=require('node:events')
const {Readable}=require('node:stream')
const server=require('./replay-server.cjs')()
const {connect}=require('../dist/adapter.js')
// Send the identical requests to the HTTP handler even on hosts that block listening.
function localRequest(url,opts={}){
 return new Promise(resolve=>{
   const req=Readable.from(opts.body?[opts.body]:[])
   Object.assign(req,{url,method:opts.method??'GET',headers:Object.fromEntries(new Headers(opts.headers))})
   server.emit('request',req,{
     writeHead(status,headers){this.status=status;this.headers=headers},
     end(body){resolve(new Response(body,{status:this.status,headers:this.headers}))}
   })
 })
}
async function main(){
 const socket=process.argv.includes('--socket')
 let request=localRequest
 if(socket){
   server.listen(0,'127.0.0.1')
   await once(server,'listening')
   const url='http://127.0.0.1:'+server.address().port
   request=(path,opts)=>fetch(url+path,opts)
 }
 const {signal}=new AbortController()
 const source=connect(request)
 assert.equal((await request('/')).status,200)
 assert.equal((await request('/jev.js')).status,404)
 await source.send({ticker:'ASTER',goal:'medium',question:'',agent:'Yoko',signal})
 const events=[]
 for await(const e of source.events(signal))events.push(e)
 assert.equal(events.find(e=>e.type==='verdict').payload.headline_horizon,'medium')
 await source.send({question:'What are the margins?',agent:'Remy',signal})
 const more=[]
 for await(const e of source.events(signal))more.push(e)
 assert.deepEqual(more.filter(e=>e.type==='answer').map(e=>e.actor),['news','fundamental'])
 assert.equal(more.at(-1).type,'run_finished')
 assert(source.finished)
 assert.equal(more[0].seq,events.at(-1).seq+1)
 assert.equal(more.find(e=>e.type==='answer').payload.text,'That’s Theo’s area.')
 console.log('PASS · '+(socket?'loopback':'in-process')+' HTTP handler, NDJSON, cursor, command and scripted handoff')
}
main().catch(e=>{console.error(e);process.exitCode=1}).finally(()=>{if(server.listening)server.close()})

const fs=require('node:fs')
const read=name=>fs.readFileSync(__dirname+'/web/'+name,'utf8')
let html=read('demo.html').replace('<link rel="stylesheet" href="desk.css">',()=>'<style>'+read('desk.css')+'</style>')
 .replace(/<script src="([^"]+)"><\/script>/g,(_,file)=>'<script>'+read(file)+'</script>')
for(const name of ['speakers','meeting']){
 const uri='data:image/png;base64,'+fs.readFileSync(__dirname+'/web/'+name+'.png').toString('base64')
 html=html.replaceAll('src="'+name+'.png"', 'data-sheet="'+name+'"')
 html=html.replace('</main>','</main><script>document.querySelectorAll("[data-sheet='+name+']").forEach(el=>el.src="'+uri+'")</script>')
}
fs.writeFileSync(__dirname+'/Roundtable.html',html)
// The deployment is an allowlist, never a copy of the entire web directory.
const deploy=__dirname+'/dist'
const allow=['index.html','adapter.js','protocol.js','desk.js','panel.js','desk.css','meeting.webp','speakers.webp']
fs.mkdirSync(deploy,{recursive:true})
for(const file of fs.readdirSync(deploy))if(!allow.includes(file))throw Error('Unexpected file in dist: '+file)
for(const file of allow)fs.copyFileSync(__dirname+'/web/'+file,deploy+'/'+file)

// Annotate legacy source files in a separate kit. Preview by default.
const fs=require('node:fs'),path=require('node:path')
if(!process.argv[2])throw Error('Usage: node scripts/mark-spaces.cjs KIT_ROOT [--apply]')
const root=fs.realpathSync(process.argv[2]),apply=process.argv.includes('--apply')
const message='Superseded by Roundtable as the live conversation view.'
const candidates=[]
for(const dir of ['', 'docs','docs/decisions','docs/design','web']){
 const folder=path.join(root,dir)
 if(!fs.existsSync(folder)||!fs.realpathSync(folder).startsWith(root+path.sep)&&folder!==root)continue
 for(const f of fs.readdirSync(folder,{withFileTypes:true})){
   if(!f.isFile())continue
   if(f.name==='spaces-2026-12-14.md'||(dir==='web'&&/^spaces-.*\.(html?|[cm]?[jt]sx?|css|md)$/i.test(f.name)))candidates.push(path.join(folder,f.name))
 }
}
for(const file of candidates){
 const original=fs.readFileSync(file,'utf8')
 if(original.includes(message))continue
 const comment=/\.md$/i.test(file)?'> '+message:/\.html?$/i.test(file)?'<!-- '+message+' -->':'/* '+message+' */'
 const updated=original.replace(/^(\uFEFF?(?:#![^\n]*\n)?|#![^\n]*\n|)/,prefix=>prefix+comment+'\n')
 console.log(apply?'Marking':'Would mark',path.relative(root,file))
 if(apply)fs.writeFileSync(file,updated)
}
if(!candidates.length)console.log('No legacy files found in this kit.')

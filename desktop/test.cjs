const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),os=require('node:os')
const pic=new Function('require','module',fs.readFileSync(path.join(__dirname,'plugins/contour-progress/init.js'),'utf8')+'\nreturn picture')(()=>({defineWindow:f=>f}),{})
;(async()=>{
for(const name of ['opencode-agr','opencode-maxviz']){
 const temp=fs.mkdtempSync(path.join(os.tmpdir(),'meter-test-'))
 try{
 const base=path.join(temp,name),root=path.join(base,'projects','sample','jobs','fixture')
 process.env.LOCALAPPDATA=temp
 fs.cpSync(path.join(process.argv[2],'ROOT',name,'.opencode'),path.join(base,'.opencode'),{recursive:true})
 fs.mkdirSync(path.join(root,'work'),{recursive:true})
 const code=fs.readFileSync(path.join(base,'.opencode/plugins/oc-production.ts'),'utf8').replace(/^import .*$/gm,'').replace('export default','return')
 const plugin=new Function("Plugin","Tool","fs","path",code)({define:x=>x},{Error},fs,path)
 const h={},hook=(k,f)=>h[k]=f,tools={},sessionID='ses_qa_m'
 const data={project:'sample',job:'fixture',root,phase:'production',plan:['A','B','C','D','verify']}
 const snapshot=()=>JSON.parse(fs.readFileSync(path.join(base,'.opencode/progress',sessionID+'.json'),'utf8'))
 await plugin.setup({location:{directory:base},session:{hook},tool:{hook,transform:f=>f({list:()=>[],add:t=>tools[t.name]=t})},storage:{get(){},set(){},remove(){}}})
 const work=async(tool,phase)=>{
   data.phase=phase
   fs.writeFileSync(path.join(root,'passport.json'),JSON.stringify(data))
   await h['execute.after']({tool,sessionID,input:data,status:'completed',result:{content:JSON.stringify(data)}})
 }
 await work('workspace_begin','production')
 assert.equal(snapshot().total,5)
 assert.equal(JSON.parse(fs.readFileSync(path.join(base,'.opencode/project-chats.json'),'utf8')).links[sessionID],'sample')
 const input={job:data.job,completed:3,total:5,stage:'Проверяю',remaining_minutes:7}
 const step=async(i,id=sessionID)=>JSON.parse((await tools.task_progress.execute(i,{sessionID:id})).content).updated
 assert(!await step(input,'ses_other'))
 assert(!await step({...input,job:'other'}))
 assert(!await step({...input,completed:5}))
 assert(await step(input))
 const now=Date.now(),active={busy:true}
 let v=snapshot(),r=pic(active,v,null,now,now)
 assert(r.right.includes('7 мин')&&r.pct===60)
 assert(pic({status:'waiting-question'},v,null,now,now).right.includes('ответ'))
 const op={tool:'maxdev_execute_maxscript',total:100,done:75,counter_age_s:3,elapsed_s:120,eta_s:40,phase:'running'}
 v.operationStart=now-120000;v.operation=op.tool
 assert.equal(pic(active,v,op,now,now).part,75)
 assert.equal(pic(active,v,{...op,counter_age_s:60},now,now).part,undefined)
 await work('workspace_verify','production')
 assert.equal(pic(active,snapshot(),null,now,now).pct,60)
 await work('workspace_verify','verified')
 assert.equal(pic({},snapshot(),null,now,now).pct,100)
 assert(!await step(input))
 await work('workspace_accept','accepted')
 assert.equal(pic({},snapshot(),null,now,now).left,'Принято')
 console.log(name,'PASS')
 }finally{fs.rmSync(temp,{recursive:true,force:true})}
}
})().catch(err=>{console.error(err);process.exitCode=1})

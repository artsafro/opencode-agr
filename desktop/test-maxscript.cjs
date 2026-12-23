// Offline. No DCC, project, server or real session access.
const fs=require('node:fs'),os=require('node:os'),path=require('node:path')
const assert=require('node:assert/strict'),{createHash}=require('node:crypto')
const main='maxdev_execute_maxscript',alt='maxviz_max_run_script'
const cases=[
  ['eof','local ln=readLine f\nwhile ln != undefined do (ln=readLine f)','-- Runtime error: Read past end of file',/eof fh/],
  ['reserved','for FN in files do print FN','MAXScript execution failed: -- Syntax error: at function, expected name',/fileName/],
  ['reserved','local fn = ""','-- Syntax error: at function, expected name',/fileName/],
  ['array','local chunk=#(); append log (chunk names join:"; ")','-- Type error: Call needs function or class, got: #(1)',/item.name/],
  ['bool','out += "found=" + (m != undefined) + "\\n"','-- Unable to convert: true to type: String',/as string/]
]
async function test(profile,temp){
  const base=path.join(temp,profile),root=path.join(base,'jobs','sample')
  process.env.LOCALAPPDATA=temp
  const home=path.join(base,'.opencode')
  const from=path.join(process.argv[2],'ROOT',profile,'.opencode')
  fs.mkdirSync(path.join(home,'plugins'),{recursive:true})
  for(const f of ['pipeline.md','plugins/oc-production.ts'])fs.copyFileSync(path.join(from,f),path.join(home,f))
  const src=fs.readFileSync(path.join(home,'plugins','oc-production.ts'),'utf8').replace(/^import .*$/gm,'').replace("export default","return")
  const plugin=new Function('Plugin','Tool','fs','path','createHash',src)({define:x=>x},{Error:class extends Error{constructor(x){super(x.message)}}},fs,path,createHash)
  const h={}, hook=(n,f)=>h[n]=f, sessionID='ses_test_local'
  const db=new Map(), job={root,project:'qa',job:'sample',phase:'production'}
  fs.mkdirSync(path.join(root,'work'),{recursive:true})
  fs.mkdirSync(path.join(root,'scripts'))
  fs.writeFileSync(path.join(root,'passport.json'),JSON.stringify(job))
  await plugin.setup({location:{directory:base},session:{hook},tool:{hook,transform:f=>f({list:()=>[],add(){}})},storage:{get:k=>db.get(k),set:(k,v)=>db.set(k,v)}})
  let i=0
  const event=(tool,input={})=>({id:'ev'+(++i),tool,sessionID,input})
  const before=e=>h['execute.before'](e)
  const after=(e,obj)=>h['execute.after']({...e,status:'completed',result:{content:[{type:'text',text:typeof obj==='string'?obj:JSON.stringify(obj)}]}})
  async function prompt(id=sessionID){
    const e={messages:[],tools:{},sessionID:id,system:[]}
    await h.context(e)
    return e.system.map(x=>x.text).filter(x=>x.startsWith('Проверка после сбоя')).join(' ')
  }
  await after(event('workspace_begin'),job)
  await after(event('maxdev_list_max_instances'),{instances:[{pid:42}]})
  await after(event('maxdev_select_max_instance'),{target_pid:42})
  await after(event('maxdev_query_scene',{action:'overview'}),{objectCount:10})
  await after(event('workspace_preflight'),{ready:true,job:job.job,reserve_pid:42})
  await after(event('maxviz_max_scene_summary'),{})
  const primary=code=>event(main,{code})
  const reserve=script=>event(alt,{activity:'Inspect materials',script,instance_id:'pid-42'})
  const lock=path.join(temp,'OpenCode-Mnemos','operations','max-42.json')
  const success=async e=>{await before(e);assert(fs.existsSync(lock));await after(e,{ok:true});assert(!fs.existsSync(lock))}
  for(const [kind,bad,msg,tip] of cases){
    for(const mk of [primary,reserve]){
      const e=mk('-- ignored\n'+bad)
      await assert.rejects(()=>before(e),tip)
      assert(!fs.existsSync(lock))
      await h['execute.after']({...e,status:'error',error:{message:'rejected'}})
      assert.match(await prompt(),/Стр. 2/)
    }
    const code='print "fixture'+i+'"',e=primary(code)
    await before(e)
    await after(e,{ok:false,error:{message:msg,code:'BAD_PARAM',retryable:false}})
    assert.equal(await prompt('other'),'')
    assert.match(await prompt(),tip)
    assert.equal(await prompt(),'')
    assert.equal(JSON.parse(fs.readFileSync(path.join(root,'work','oc-events.json'))).at(-1).kind,'mxs_'+kind)
    await assert.rejects(()=>before(reserve(code)),/уже завершился/)
    assert(!fs.existsSync(lock))
    await success(primary(code+' -- amended'))
  }
  for(const ok of [
    'fn calc x = x\nfor fileName in files do print fileName',
    'while not (eof fh) do (local line = readLine fh)',
    'local line=file.ReadLine()\nwhile line != undefined do (line=file.ReadLine())',
    'local chunk=#(); for item in chunk do (out += item.name)',
    'out += "found=" + ((m != undefined) as string)',
    'print "for fn in a" -- local fn = 1\n/* local fn */ local \'fn\' = 2'
  ])await success(primary(ok))
  const file=path.join(root,'scripts','example.ms')
  fs.writeFileSync(file,'local fn = 3')
  await assert.rejects(()=>before(primary('fileIn @"'+file+'"')),/fileName/)
  await assert.rejects(()=>before(event(alt+'_file',{filePath:file,activity:'Inspect materials',instance_id:'pid-42'})),/fileName/)
  fs.writeFileSync(file,'local fileName = "test"')
  await success(primary('fileIn @"'+file+'"'))
  const e=primary('print 123')
  await before(e)
  await after(e,'{"ok":false,"error":{"message":"Read past end of file\nCut, 10 B')
  assert.match(await prompt(),/eof fh/)
  await assert.rejects(()=>before(primary('print 123')),/уже завершился/)
  const timeout=primary('print 456')
  await before(timeout)
  await after(timeout,{ok:false,error:{message:'TIMEOUT',code:'BAD_PARAM'}})
  assert.equal(JSON.parse(fs.readFileSync(lock)).state,'uncertain')
  assert.match(await prompt(),/Истекло время/)
  console.log(profile,'PASS · before, after, fileIn, both bridges, retry isolation, timeout lock')
}
;(async()=>{
  for(const profile of ['opencode-agr','opencode-maxviz']){
    const temp=fs.mkdtempSync(path.join(os.tmpdir(),'maxscript-hooks-'))
    try{await test(profile,temp)}finally{fs.rmSync(temp,{recursive:true,force:true})}
  }
})().catch(e=>{console.error(e);process.exitCode=1})

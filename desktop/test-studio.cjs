// Exercise the window controller against a synthetic, read-only workspace and offline OpenCode API.
const assert=require("node:assert/strict")
const {controller,descendants,pathOK}=require("./plugins/contour-panel/studio")
const ui=new Proxy({},{get:(_,type)=>(p,children)=>({type,p,children})})
const cell=(...children)=>({children})
function get(rows,key){
    for(const a of rows){
        if(a?.p?.key===key)return a
        if(Array.isArray(a?.children)){const f=get(a.children,key);if(f)return f}
    }
}
for(const p of ["/outside","projects/../x","projects/.. /x","projects/C:","jobs/s\\bad",".opencode/auth.json","jobs//file"])assert(!pathOK(p))
async function run(profile){
    const mode=profile==="agr"?"AGR":"MaxViz"
    const key="opencode-"+profile,s={id:"ses_local",serverId:"local",directory:"C:/Test/"+key}
    const child=(id,parentId,directory=s.directory)=>({id,parentId,directory,title:id,busy:true,cost:0.01})
    const all=[child("c2","c1"),child("c1",s.id),child("foreign",s.id,"D:/x"),child("loop","loop")]
    assert.deepEqual(descendants(s,all).map(x=>x.id),["c1","c2"])
    const root="projects/Дом",job=root+"/jobs/Scene",past=root+"/jobs/Past",cp="cp-20261001T100000123456Z-11111111"
    const card={profile:mode,job:"Scene",project:"Дом",phase:"verified",task:"Create model",reuse:{cases:[{job:"Past"}]}}
    const fixtures={
        ".opencode/project-chats.json":{schema:1,contour:key,links:{[s.id]:"Дом"}},
        [".opencode/progress/"+s.id+".json"]:{sid:s.id,schema:1,job:"Scene",phase:"verified",op:job+"/work/oc-progress.json"},
        [root+"/workspace.json"]:{title:"Дом A"},
        [job+"/passport.json"]:card,
        [past+"/passport.json"]:{...card,phase:"accepted",job:"Past",retrospective:{worked:["Fine"],failed:["Try again"],reusable:["Template"]}},
        [past+"/accepted/receipt.json"]:{profile:mode,project:"Дом",job:"Past",mnemos:"saved"},
        ["checkpoints/"+cp+".json"]:{id:cp,profile:mode,project:"Дом",goal:"Verify",decisions:["Chosen"]}
    }
    const dirs={projects:["Дом/","Other/"],[root]:["jobs/","OBJECT.md"],[root+"/jobs"]:["Scene/","Past/"],
        [job]:["inbox/","scene/"],[job+"/previews"]:["old.png","new.jpg","ignore.txt"],[past+"/exports"]:["render.webp","maps/"],checkpoints:[cp+".json"]}
    let routed=s,controllerReset,queue=[],rows=[],page="files",draft="",opened="",tab=""
    const services={
        Sessions:{List:()=>all,Routed:()=>routed,RoutedChanged:{Connect:f=>controllerReset=f}},
        Server:{EncodeUri:encodeURIComponent,RequestAsync:async(method,url)=>{
            assert.equal(method,"GET")
            let data=[]
            if(url.endsWith("/diff"))data=[{file:root+"/OBJECT.md",additions:4},{file:"projects/Other/other.txt"},{file:"projects/Дом/../../x"}]
            if(url.includes("/message"))data=[{id:"m",content:[{type:"tool",name:"mnemos_context",state:{status:"completed",input:{project:"Дом"},content:[{type:"text",text:JSON.stringify({scope:"project-дом",memory:"Remember"})}]}}]}]
            if(url.includes("parentID="+s.id))data=[{id:"ext",parentID:s.id,title:"Agent task",location:{directory:s.directory},time:{created:20,idle:100},outcome:"succeeded"}]
            return {ok:true,json:{data}}
        }},
        Workspace:{ReadFileAsync:async p=>({text:JSON.stringify(fixtures[p])}),ListDirAsync:async p=>{
            assert(pathOK(p));assert(!p.endsWith("/maps"))
            return (dirs[p]||[]).map((n,i)=>({name:n.replace(/\/$/,""),isDir:n.endsWith("/"),size:12,modified:100-i}))
        },Relative:p=>p,OpenFile:(id,p)=>opened=p},
        Composer:{Text:()=>draft,SetText:t=>draft=t,Directory:()=>s.directory,Focus(){}},
        Images:{LoadWorkspace:p=>{assert(pathOK(p));return p},State:()=>({status:"loaded"})},
        Toast:{Info(){}},Tabs:{Open:o=>tab=o.sessionId},System:{Reveal:p=>opened=p}
    }
    const helpers={ui,sub:(v,key,t,b,f)=>ui.btn({key,onPress:f}),section:items=>({children:items}),line:cell,heading:cell,text:cell,tiny:cell,
        panelRow:(key,label,onPress,children)=>ui.row({key,label,onPress},children),button:(key,label,onPress)=>ui.btn({key,label,onPress}),
        stamp:String,preview:v=>String(v||""),elapsed:String,changed:{Fire(){}},go:k=>page=k,spawn:f=>queue.push(f)}
    const c=controller({GetService:n=>services[n]},helpers)
    function render(){rows=[];c.render({Handler:f=>f},routed,page,rows)}
    async function show(p){page=p;render();while(queue.length)await queue.shift()();render();assert(!JSON.stringify(rows).includes("Не удалось прочитать данные"))}
    async function click(key){const el=get(rows,key);assert(el,"Missing "+key);el.p.onPress();await show(page)}
    const has=t=>JSON.stringify(rows).includes(t)
    await show("files");assert(has("Дом A"));await click("files-job");assert(has("inbox"));await click("files-diff")
    assert(has("OBJECT.md")&&!has("other.txt"));await click("fs-0");assert.equal(opened,root+"/OBJECT.md")
    await show("gallery");assert(has("new.jpg")&&has("render.webp"));await click("shot-0")
    await click("shot-ok");assert.equal(draft,"/accept");await click("shot-fix");assert.equal(draft,"/accept")
    await click("shots-pair");await click("shot-0");assert(get(rows,"B-open"));await click("shots-flip")
    await click("shots-back");await show("passport");assert(has("Verify"));await click("object-memory")
    assert(has("Remember")&&has("Сохранено"));await click("case-0");assert(has("Template")&&has("Try again"))
    await click("scripts");assert.equal(page,"files");assert(has("Past/scripts"))
    await show("agents");assert(has("Agent task")&&has("c2")&&!has("foreign"));await click("agent-0");assert.equal(tab,"c1")
    page="gallery";render();controllerReset();routed={...s,id:"ses_other"};dirs.projects=[]
    await show("gallery");assert(!has("Дом A")&&!has("new.jpg"))
    console.log(profile,"PASS · files, diff, A/B, drafts, memory, checkpoints, subagents, session isolation")
}
;(async()=>{for(const k of ["agr","maxviz"])await run(k)})().catch(e=>{console.error(e);process.exitCode=1})

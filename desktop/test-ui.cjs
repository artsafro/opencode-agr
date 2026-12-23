// Offline desktop contract tests. Nothing is sent to a model or production session.
// Rune exposes UTC Date fields and provides the local offset via System.UtcOffset.
process.env.TZ="UTC"
const fs=require("node:fs"), path=require("node:path"), assert=require("node:assert/strict"), vm=require("node:vm")
const base=path.join(__dirname,"plugins")
const metrics=require("./plugins/contour-panel/metrics")
const {split,digest,status,preview}=metrics
function tools(){
    const part={type:"tool",id:"call",name:"maxdev_execute_maxscript",state:{status:"running"},time:{created:2000,ran:3000}}
    const msg={type:"assistant",id:"step",time:{created:1000},content:[part]}
    const feed=digest([msg])
    assert.equal(status({busy:true},feed,63000).stale,true)
    assert.equal(status({busy:true},feed,63000,0,62000).stale,false)
    assert.equal(status({busy:true,status:"waiting-question"},feed,79000).stale,false)
    assert.equal(status({busy:false},feed,79000).current,false)
    part.state={status:"completed",content:[{text:'{"ok":false,"error":{"code":"TIMEOUT"}}'}]}
    assert.match(digest([msg]).calls[0].note,/Тайм-аут/)
    part.state.content[0].text=JSON.stringify({ok:false,error:{type:"MAXScriptError",message:"Read past end of file"}})
    assert.match(digest([msg]).calls[0].note,/концом файла/)
    part.state={status:"error",error:"permission denied"}
    assert.match(digest([msg]).rows[0].note,/разрешения/)
    assert.equal(preview("password=abc",32),"Текст скрыт")
    assert.equal(split({buckets:[{id:"mcp",tokens:8},{id:"files",tokens:20}]}).sum,28)
}
const signal=()=>{const f=[];return {Connect:g=>f.push(g),Version:()=>0,Fire:(...a)=>f.forEach(g=>g(...a))}}
const tick=()=>new Promise(r=>setImmediate(r))
const ui=new Proxy({},{get:(o,type)=>(p,children)=>({type,p,children})})
const find=(x,k)=>x?.p?.key===k?x:Array.isArray(x?.children)?x.children.map(y=>find(y,k)).find(Boolean):undefined
async function test(dir){
    const ctrl={},patch=[],notices=[],go=[],drafts=[]
    let prefs={fold:{}},saved=false
    const s={id:"ses_demo",directory:"C:\\test\\opencode-"+dir,title:"Test",serverId:"local",status:"idle",updated:1}
    const point="cp-20261223T094731358724Z-a7c2043c"
    const entries=[{type:"assistant",id:"msg_a",time:{created:1,completed:120,firstToken:20},tokens:{output:12},
        content:[{type:"tool",name:"workspace_checkpoint",time:{ran:20,completed:80},state:{status:"completed",content:[{text:JSON.stringify({id:point})}]}}]}]
    function info(){return {id:s.id,title:s.title,location:{directory:s.directory},time:{archived:saved?200:undefined}}}
    const server={IsLocal:()=>true,EncodeUri:encodeURIComponent,RequestAsync:async(m,p,body)=>{
        if(p.includes("/api/fs/"))return {ok:true,json:{schema:1,contour:"opencode-"+dir,links:{}}}
        if(m==="PATCH"){
            assert.equal(p,"/api/session/ses_demo");assert.equal(Object.keys(body).join(","),"archived")
            saved=body.archived;patch.push(saved)
        }else assert.equal(m,"GET")
        const data=p.includes("/message")?entries:p.includes("/api/session?")?[info(),{id:"ses_old",location:{directory:"D:/tests/opencode-"+dir},time:{archived:123}}]:info()
        return {ok:true,json:{data}}
    },Resource:()=>({json:{data:{buckets:[{id:"files",tokens:55}],window:{measured:90,limit:100}}}})}
    const svc={
        System:{UtcOffset:()=>10800},
        Sessions:{List:()=>[s],Routed:()=>s,Get:()=>s,RoutedChanged:signal(),Changed:signal()},
        Workspace:{ReadFileAsync:async()=>({})},Layout:{PanelState:()=>"visible",OpenDraft:x=>drafts.push(x)},
        Server:server,Timeline:{Turns:()=>[],ScrollToMessage:(...v)=>go.push(v)},Store:{Value:()=>({Get:()=>prefs,Set:x=>prefs=x,Version:()=>0})},
        Toast:{Success:()=>{},Info:()=>{},Error:()=>assert.fail("Unexpected error toast")},Notifications:{Notify:x=>notices.push(x)}
    }
    const ctx={GetService:x=>svc[x],AddPanel:p=>ctrl[p.id]=p,AddSlot:p=>ctrl[p.id]=p,AddCommand:()=>{},CreateSignal:signal}
    const settings={setInterval:()=>{},task:{defer:f=>setImmediate(f),spawn:f=>f(),delay:()=>{}},require:n=>n.includes("plugin")?{defineWindow:f=>f(ctx)}:n.includes("ui")?ui:n==="./studio"?require("./plugins/contour-panel/studio"):metrics}
    for(const name of ["contour-projects","contour-panel"])vm.runInNewContext(fs.readFileSync(path.join(base,name,"init.js"),"utf8"),{module:{},...settings})
    const render=k=>ctrl[k].render({Handler:f=>f},{})
    const click=(key,k="objects")=>{const node=find(render(k),key);assert(node,key);node.p.onPress()}
    render("main");await tick();await tick()
    click("panel-history","main");click("scope-point","main")
    click("point-0","main");assert.equal(go[0][1],"msg_a")
    click("resume-0","main");assert.equal(drafts[0].prompt,"/takeover "+point)
    click("panel-context","main");assert.match(JSON.stringify(render("main")),/Занято  ·  90 %/)
    click("panel-tools","main");assert.match(JSON.stringify(render("main")),/Рабочая папка/)
    click("panel-now","main");assert.match(JSON.stringify(render("main")),/workspace_checkpoint/)
    assert.match(JSON.stringify(render("main")),/03:00/)
    const event=(busy,status)=>{s.busy=busy;s.status=status;svc.Sessions.Changed.Fire(s)}
    event(true,"busy");click("actions-ses_demo");assert(!find(render("objects"),"archive-ses_demo"))
    event(true,"waiting-question");event(true,"waiting-question");assert.equal(notices.length,1)
    event(true,"busy");event(false,"idle");assert.equal(notices.length,2);await tick()
    click("pin-ses_demo");assert.equal(prefs.pins.ses_demo,true)
    click("filter-pins");click("actions-ses_demo");click("archive-ses_demo")
    assert.equal(patch.length,0);click("archive-ses_demo");await tick();assert(saved)
    click("filter-archive");assert(!find(render("objects"),"chat-ses_old"));click("actions-ses_demo");click("archive-ses_demo");await tick()
    assert.deepEqual(patch,[true,false]);assert(!saved)
    console.log(dir,"PASS · activity, history, context, MCP, alerts, pin, archive, restore")
}
;(async()=>{tools();await test("agr");await test("maxviz")})().catch(e=>{console.error(e);process.exitCode=1})

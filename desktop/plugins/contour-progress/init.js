const plugin=require("@opencode/plugin")
const ui=require("@opencode/ui")
const pathKey=d=>String(d||"").replace(/\\/g,"/").replace(/\/+$/,"").toLowerCase()
const eligible=s=>s&&/\/opencode-(agr|maxviz)$/.test(pathKey(s.directory))&&/^[a-z0-9_-]+$/i.test(s.id)
const seconds=x=>Math.max(0,Math.round(x/1000))
function duration(s){
    const m=Math.ceil(s/60)
    return s<60?"< 1 мин":m<60?m+" мин":Math.floor(m/60)+" ч"+(m%60?" "+m%60+" мин":"")
}
function short(s,n){
    const t=String(s||"").replace(/\s+/g," ").trim()
    return t.length>n?t.slice(0,n-1)+"…":t
}
function picture(s,data,op,now,start){
    const active=s.busy||s.status==="busy"
    const wait=s.status==="waiting-permission"?"Нужно разрешение":s.status==="waiting-question"?"Нужен ответ":""
    const error=s.status==="error"
    const ready=data&&(data.phase==="verified"||data.phase==="accepted")
    const total=data&&data.total>0?Math.min(data.total,100):0
    const done=total?Math.max(0,Math.min(total,data.done||0)):0
    const pct=ready?100:total?Math.min(99,Math.floor(done*100/total)):null
    const color=wait||error?"#edae58":ready?"#46c6a1":active?"#69b1fb":"#95a4b6"
    let label=ready?(data.phase==="accepted"?"Принято":"Проверено · ждёт приёмки"):data&&data.stage||"Подготовка"
    const right=[]
    if(wait)right.push(wait)
    else if(error)right.push("Проверьте ошибку")
    else if(ready)right.push("100%")
    else if(!active)right.push("Пауза")
    else if(data&&data.deadline>now)right.push("Осталось "+(data.deadline-now>=60000?"≈ ":"")+duration(seconds(data.deadline-now)))
    else if(data&&data.deadline>0)right.push("Уточняю время")
    else if(start&&now-start>=60000)right.push("Прошло "+duration(seconds(now-start)))
    else right.push("Оцениваю время")
    if(pct!==null&&!ready)right.unshift(pct+"%")
    let left=total&&!ready?done+" из "+total+"  ·  ":""
    left+=short(label,ready?38:27)
    const row={left,right:right.join("  ·  "),pct,color}
    if(active&&data&&data.operationStart&&now-data.operationStart>4000&&!ready){
        const app=(data.operation||"").split("_")[0]
        const name=({maxdev:"3ds Max",maxviz:"3ds Max",blender:"Blender",revit:"Revit",autocad:"AutoCAD",rizomuv:"RizomUV"})[app]||"Операция"
        const elapsed=seconds(now-data.operationStart)
        row.sub=name+"  ·  "+Math.floor(elapsed/60)+" мин "+elapsed%60+" с"
        if(op&&op.tool===data.operation&&op.phase==="running"&&op.total>0&&op.done>=0&&op.done<=op.total&&op.counter_age_s<30&&Math.abs(op.elapsed_s-elapsed)<=10){
            row.sub=name+"  ·  "+op.done+" / "+op.total
            if(op.eta_s>0)row.sub+="  ·  ≈ "+duration(op.eta_s)+" до конца операции"
            row.part=Math.floor(100*op.done/op.total)
        }
    }
    return row
}
function bar(pct,color,h){
    const row=[]
    const value=pct===null?0:pct
    if(value>0)row.push(ui.box({grow:value,h,fill:color}))
    if(value<100)row.push(ui.spacer({grow:100-value}))
    return ui.row({w:"full",h,fill:"surface-2",radius:3,clip:true},row)
}
function draw(r){
    const children=[
        ui.row({w:"full",align:"center",justify:"between",gap:10},[
            ui.text(r.left,{size:12,weight:"medium",color:"text-chrome",minW:0,shrink:true,truncate:true,wrap:false}),
            ui.text(r.right,{size:12,weight:"medium",color:r.color,shrink:false})
        ]),
        bar(r.pct,r.color,5)
    ]
    if(r.sub)children.push(ui.text(r.sub,{size:11,color:"text-weak",wrap:true}))
    if(r.part!=null)children.push(bar(r.part,"#6acac2",3))
    return ui.col({w:"full",gap:6,pad:8,shrink:false},children)
}
module.exports=plugin.defineWindow(ctx=>{
    const sessions=ctx.GetService("Sessions"),workspace=ctx.GetService("Workspace"),server=ctx.GetService("Server")
    const signal=ctx.CreateSignal()
    let key="",serial=0,current=null,operation=null,started=0,waiting=false,busy=false,loaded=false
    const local=s=>eligible(s)&&server.IsLocal()
    async function read(p){
        try{const res=await workspace.ReadFileAsync(p);return JSON.parse(res.text)}catch{return null}
    }
    async function previous(s){
        try{
            const res=await server.RequestAsync("GET","/api/session/"+server.EncodeUri(s.id)+"/message?limit=16&order=desc",undefined,{timeout:4})
            if(!res.ok||!res.json||!Array.isArray(res.json.data))return null
            for(const m of res.json.data){
                if(m.type==="user")break
                if(m.type!=="assistant"||!Array.isArray(m.content))continue
                for(const p of m.content.slice().reverse()){
                    if(p.type!=="tool")continue
                    if(p.name==="workspace_begin"||p.name==="workspace_takeover")return null
                    if(p.name!=="workspace_verify"&&p.name!=="workspace_accept")continue
                    if(!p.state||p.state.status!=="completed")return null
                    const v=JSON.parse(p.state.content[0].text)
                    if(v.phase==="accepted"||v.phase==="verified")return {phase:v.phase,job:v.job}
                    return null
                }
            }
        }catch{}
        return null
    }
    async function refresh(){
        const s=sessions.Routed()
        if(!local(s)||s.id!==key||waiting)return
        const ticket=serial
        waiting=true
        try{
            let v=await read(".opencode/progress/"+s.id+".json"),op=null
            if(ticket!==serial)return
            if(!v||v.sid!==s.id||v.schema!==1)v=null
            if(!v&&!s.busy&&!loaded)v=await previous(s)
            if(v&&s.busy&&v.operationStart&&Date.now()-v.operationStart>960000)v.operationStart=0
            if(v&&s.busy&&v.operationStart&&typeof v.op==="string"&&/^(projects\/[^/]+\/)?jobs\/[^/]+\/work\/oc-progress\.json$/.test(v.op)&&!v.op.includes(".."))op=await read(v.op)
            if(ticket!==serial)return
            if(v&&s.busy&&v.updated&&v.updated<started-2500&&v.phase!=="production")v=null
            if(v||s.busy||!loaded)current=v
            operation=op
            loaded=true
            signal.Fire()
        }finally{if(ticket===serial)waiting=false}
    }
    function route(){
        serial++;waiting=false;current=null;operation=null;loaded=false
        const s=sessions.Routed()
        key=local(s)?s.id:"";busy=!!(s&&s.busy);started=busy?Date.now():0
        signal.Fire()
        if(key)task.spawn(refresh)
    }
    sessions.RoutedChanged.Connect(route)
    sessions.Changed.Connect(s=>{
        if(!s||s.id!==key)return
        if(busy!==!!s.busy){
            route()
            if(!s.busy)task.delay(1,refresh)
        }
    })
    setInterval(()=>{
        const s=sessions.Routed()
        if((local(s)?s.id:"")!==key||(key&&!!s.busy!==busy))route()
        else if(key&&busy)task.spawn(refresh)
    },2500)
    ctx.AddSlot({id:"progress",at:"composer.before",order:6,render:(view,props)=>{
        signal.Version()
        const s=sessions.Routed()
        if(props.draft||!local(s)||s.id!==key||(props.sessionId&&s.id!==props.sessionId))return null
        if(!current&&!s.busy&&s.status!=="waiting-permission"&&s.status!=="waiting-question")return null
        return draw(picture(s,current,operation,Date.now(),started))
    }})
    route()
})

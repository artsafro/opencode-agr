const plugin=require("@opencode/plugin")
const ui=require("@opencode/ui")
const norm=d=>String(d||"").replace(/\\/g,"/").replace(/\/+$/,"").toLowerCase()
const title=p=>p.replace(/^СОШ_([^_]+)_[^_]+$/i,"$1").replace(/_/g," ")
const roots=["opencode-agr","opencode-maxviz"]
const eligible=s=>s&&!s.parentId&&(!s.serverId||s.serverId==="local")&&roots.includes(norm(s.directory).split("/").pop())
const clean=v=>typeof v==="string"&&v.length<=100&&!/[\\/\x00-\x1f]/.test(v)&&v!==".."&&v!=="."
const txt=(v,c="text-chrome",size=13,bold=false)=>ui.text(v,{size,weight:bold?"medium":"regular",color:c,shrink:true,minW:0,truncate:true,wrap:false})
const icon=(name,c="text-weak",size=14)=>ui.icon(name,{color:c,size})
function tree(items,index){
    const groups=[]
    for(const name of roots){
        const all=items.filter(s=>eligible(s)&&norm(s.directory).endsWith("/"+name))
        const dirs=all.map(s=>norm(s.directory)).filter((x,i,a)=>a.indexOf(x)===i)
        for(const k of dirs){
            const own=all.filter(s=>norm(s.directory)===k).sort((a,b)=>(b.updated||0)-(a.updated||0))
            const map=index[k]||{}
            const folders=[]
            for(const s of own){
                const project=clean(map[s.id])?map[s.id]:""
                let folder=folders.find(f=>f.project===project)
                if(!folder){folder={project,sessions:[]};folders.push(folder)}
                folder.sessions.push(s)
            }
            folders.sort((a,b)=>Number(!a.project)-Number(!b.project))
            groups.push({k,name,dir:own[0].directory,folders,items:own})
        }
    }
    return groups
}
module.exports=plugin.defineWindow(ctx=>{
    const sessions=ctx.GetService("Sessions"),tabs=ctx.GetService("Tabs"),layout=ctx.GetService("Layout")
    const server=ctx.GetService("Server"),workspace=ctx.GetService("Workspace")
    const store=ctx.GetService("Store").Value("tree",{flat:false,fold:{}})
    const signal=ctx.CreateSignal(),index={},pending={},last={},was={}
    let height=0,archived={},fetching=false
    // Sessions.List may retain archived records. Only the server knows time.archived.
    function catalog(){
        if(fetching||!server.IsLocal())return
        fetching=true
        task.spawn(async()=>{
            try{
                const res=await server.RequestAsync("GET","/api/session?limit=500",undefined,{timeout:6})
                if(!res.ok||!res.json||!Array.isArray(res.json.data))return
                const next={...archived}
                for(const s of res.json.data){
                    if(s.time&&s.time.archived)next[s.id]=true
                    else delete next[s.id]
                }
                if(JSON.stringify(next)!==JSON.stringify(archived)){archived=next;signal.Fire()}
            }catch{}finally{fetching=false}
        })
    }
    const redraw=()=>signal.Fire()
    function load(s,force){
        if(!eligible(s)||!server.IsLocal())return
        const k=norm(s.directory),now=Date.now()
        if(pending[k]||!force&&last[k]&&now-last[k]<4000)return
        last[k]=now
        pending[k]=true
        task.spawn(async()=>{
            let data=null
            try{
                const r=await server.RequestAsync("GET","/api/fs/read/.opencode/project-chats.json?location%5Bdirectory%5D="+server.EncodeUri(s.directory),undefined,{directory:s.directory,timeout:4})
                if(r.ok)data=r.json||JSON.parse(r.text)
            }catch{}
            try{
                const routed=sessions.Routed()
                if(!data&&routed&&norm(routed.directory)===k)data=JSON.parse((await workspace.ReadFileAsync(".opencode/project-chats.json")).text)
            }catch{}
            pending[k]=false
            if(data&&data.schema===1&&data.links&&data.contour===k.split("/").pop()&&JSON.stringify(index[k])!==JSON.stringify(data.links)){
                index[k]=data.links
                redraw()
            }
        })
    }
    function sync(){
        catalog()
        const seen={}
        for(const s of sessions.List()||[]){
            if(!eligible(s))continue
            const k=norm(s.directory)
            if(seen[k])continue
            seen[k]=true
            load(s,true)
        }
    }
    sessions.Changed.Connect(s=>{
        if(!eligible(s))return
        const ended=was[s.id]&&!s.busy
        was[s.id]=s.busy
        if(ended||s.busy||!index[norm(s.directory)])load(s,ended)
    })
    sessions.RoutedChanged.Connect(s=>{if(eligible(s))load(s,true);redraw()})
    task.defer(sync)
    setInterval(()=>{if(server.IsLocal()&&!store.Get().flat)sync()},30000)
    ctx.AddSlot({id:"measure",at:"window.right",render:(view,props)=>{
        const h=Math.round(props.height||0)
        if(h&&h!==height){height=h;task.defer(redraw)}
        return null
    }})
    ctx.AddSlot({id:"objects",at:"sidebar.section",order:1,render:(view,props)=>{
        signal.Version()
        store.Version()
        if(!server.IsLocal())return null
        const list=sessions.List()||[], groups=tree(list.filter(s=>!archived[s.id]),index)
        if(!groups.length)return null
        const current=sessions.Routed(),id=current&&current.id
        const prefs=store.Get(),fold=prefs.fold||{}
        const press=f=>view.Handler(f)
        const change=key=>{const p=store.Get();store.Set({...p,fold:{...p.fold,[key]:!p.fold[key]}});redraw()}
        const small=(key,label,ico,f)=>ui.row({key,role:"button",label,help:label,w:25,h:25,radius:5,align:"center",justify:"center",hover:"surface-2",onPress:press(f)},[icon(ico,"text-weak",15)])
        const header=ui.row({w:"full",align:"center",h:28,pl:7,gap:6},[
            txt(prefs.flat?"Показать дерево проектов":"Проекты","text-weak",12,true),ui.spacer({grow:1}),
            small("mode",prefs.flat?"Сгруппировать по проектам":"Показать штатный список чатов",prefs.flat?"folder":"bullet-list",()=>{store.Set({...store.Get(),flat:!prefs.flat});if(prefs.flat)sync();redraw()})
        ])
        if(prefs.flat)return header
        const rows=[]
        for(const g of groups){
            const c=g.name==="opencode-agr"?"#77b5f8":"#58cbb7"
            const k=g.k,closed=!!fold[k]
            const group=ui.row({key:"root-"+g.name,grow:1,minW:0,h:30,align:"center",gap:6,pl:5,radius:6,hover:"surface-2",role:"button",label:g.name,help:g.dir,onPress:press(()=>change(k))},[
                icon(closed?"chevron-right":"chevron-down","text-weak",12),icon("code",c,16),txt(g.name,"text-chrome",14,true)
            ])
            rows.push(ui.row({w:"full",align:"center",mt:5},[group,small("new-"+g.name,"Новый чат в "+g.name,"plus",()=>tabs.Open({directory:g.dir,focus:true}))]))
            if(closed)continue
            for(const f of g.folders){
                const project=f.project,fkey=k+"/"+project
                const name=project?title(project):"Без проекта"
                const contains=f.sessions.some(s=>s.id===id)
                const folded=fold[fkey]===undefined?!project&&!contains&&g.folders.length>1:!!fold[fkey]
                const toggle=()=>{const p=store.Get();store.Set({...p,fold:{...p.fold,[fkey]:!folded}});redraw()}
                const groupRow=ui.row({key:"folder-"+fkey,grow:1,minW:0,h:29,pl:15,gap:5,align:"center",radius:5,hover:"surface-2",role:"button",label:name,help:project||"Чаты без подтверждённого объекта",onPress:press(toggle)},[
                    icon(folded?"chevron-right":"chevron-down","text-weak",11),icon("folder",project?c:"text-weak",14),txt(name,project?"text-chrome":"text-weak",12,true),ui.spacer({grow:1}),txt(String(f.sessions.length),"text-weak",11)
                ])
                const head=[groupRow]
                if(project)head.push(small("draft-"+fkey,"Новый чат по объекту "+name,"plus",()=>layout.OpenDraft({directory:g.dir,prompt:"Проект «"+project+"». "})))
                rows.push(ui.row({w:"full",align:"center",pr:project?0:8},head))
                if(folded)continue
                for(const s of f.sessions){
                    const selected=s.id===id
                    const attention=["waiting-question","waiting-permission","error"].includes(s.status)
                    const label=s.title||"Без названия"
                    const tall=label.length>25
                    const status=attention?"Нужно внимание":s.busy?"В работе":""
                    rows.push(ui.row({key:"chat-"+s.id,w:"full",h:tall?43:29,pl:34,pr:7,gap:7,align:"center",radius:6,hover:"surface-2",fill:selected?"surface-2":undefined,role:"button",label,help:label+(status?" · "+status:""),onPress:press(()=>tabs.Open({sessionId:s.id,server:s.serverId,focus:true}))},[
                        ui.box({w:5,h:5,radius:3,fill:attention?"#f2b052":s.busy||selected?c:"border-weak"}),
                        ui.text(label,{size:13,color:"text-chrome",weight:selected?"medium":"regular",wrap:true,maxLines:2,minW:0,shrink:true})
                    ]))
                }
            }
        }
        const h=Math.max(130,(height||590)-151)
        return ui.col({w:"full",h,shrink:false},[header,ui.col({w:"full",grow:1,minH:0,shrink:true,scrollY:true,clip:true},rows)])

    }})
})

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
    const notify=ctx.GetService("Notifications"),toast=ctx.GetService("Toast")
    let records=[],filter="all",actions="",confirm="",working="",more=null,issue=false
    const state=s=>s.status==="waiting-question"?"Нужен ответ":s.status==="waiting-permission"?"Разрешение":s.status==="error"||(!s.busy&&s.outcome==="failed")?"Ошибка":s.busy||s.status==="busy"?"В работе":s.outcome==="succeeded"?"Ответ готов":""
    const alarm=z=>z==="Нужен ответ"||z==="Разрешение"||z==="Ошибка"
    const pinned=(s,p)=>!!(p.pins||{})[s.id]
    function pin(s){
        const p=store.Get(),pins={...p.pins}
        if(pins[s.id])delete pins[s.id]
        else pins[s.id]=true
        store.Set({...p,pins});actions="";redraw()
    }
    function announce(s,z){
        if(store.Get().quiet||archived[s.id])return
        const profile=norm(s.directory).endsWith("-agr")?"AGR":"MaxViz"
        const title=profile+" · "+(z||"Ответ получен")
        try{
            notify.Notify({id:"contour-"+s.id+"-"+z+"-"+Math.floor(Date.now()/10000),title,
                body:"Открыть чат в OpenCode",sessionId:s.id,server:"local",sound:false,
                variant:z==="Ошибка"?"error":"default"})
        }catch{}
        if(sessions.Routed()?.id===s.id)toast.Info(title)
    }
    function archive(s,on){
        if(working||!eligible(s)||!server.IsLocal()||!/^ses_[a-z0-9_-]+$/i.test(s.id))return
        if(on&&confirm!==s.id){confirm=s.id;redraw();return}
        confirm="";working=s.id;redraw()
        task.spawn(async()=>{
            try{
                const url="/api/session/"+server.EncodeUri(s.id)
                const check=await server.RequestAsync("GET",url,undefined,{timeout:5})
                const current=check.json&&check.json.data
                if(!check.ok||!current||current.id!==s.id||norm(current.location?.directory)!==norm(s.directory))throw Error()
                const now=sessions.Get(s.id),time=current.time||{}
                if(on&&(now?.busy||["waiting-question","waiting-permission"].includes(now?.status)||time.busy>(time.idle||0))){
                    toast.Info("Сначала завершите работу в чате");return
                }
                if(Boolean(time.archived)!==on){
                    const res=await server.RequestAsync("PATCH",url,{archived:on},{timeout:8})
                    if(!res.ok)throw Error()
                }
                if(on)archived[s.id]=true
                else delete archived[s.id]
                actions="";toast.Success(on?"Чат в архиве":"Чат возвращён")
                catalog()
            }catch{toast.Error("Не удалось изменить архив","Проверьте соединение с локальным OpenCode.")}
            finally{working="";redraw()}
        })
    }
    function catalog(older=false){
        if(fetching||!server.IsLocal())return
        fetching=true
        task.spawn(async()=>{
            try{
                const path="/api/session?limit=500"+(older&&more?"&cursor="+server.EncodeUri(more):"")
                const res=await server.RequestAsync("GET",path,undefined,{timeout:8})
                if(!res.ok||!Array.isArray(res.json?.data))throw Error()
                const next=older?records.slice():[],flags={...archived}
                for(const raw of res.json.data){
                    if(raw.parentID||!raw.location||!raw.id)continue
                    const t=raw.time||{}
                    const s={id:raw.id,title:raw.title,directory:raw.location.directory,serverId:"local",updated:t.updated,outcome:raw.outcome}
                    if(!eligible(s))continue
                    if(t.archived)flags[s.id]=true
                    else delete flags[s.id]
                    next.push(s)
                }
                more=res.json.data.length===500?res.json.cursor?.next:null
                records=next;archived=flags;issue=false
                const checked={}
                for(const s of records){
                    const k=norm(s.directory)
                    if(!checked[k]&&!index[k]&&(!archived[s.id]||/\/opencode\/opencode-(agr|maxviz)$/.test(k))&&(!last[k]||Date.now()-last[k]>300000))load(s,false)
                    checked[k]=true
                }
            }catch{issue=true}
            finally{fetching=false;signal.Fire()}
        })
    }
    function collect(){
        const all={}
        for(const item of records)all[item.id]=item
        for(const live of sessions.List()||[])if(eligible(live))all[live.id]={...all[live.id],...live}
        // A folder with the same basename in an old test checkout is not this contour.
        // Trust a directory only after its own project index was validated.
        return Object.values(all).filter(s=>index[norm(s.directory)]||!archived[s.id])
    }
    const stages={}
    function event(s){
        const z=state(s),prior=stages[s.id],ended=was[s.id]&&!s.busy
        if(prior!==undefined&&z!==prior&&alarm(z))announce(s,z)
        else if(ended&&!alarm(z)){announce(s,"Ответ получен");catalog()}
        stages[s.id]=z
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
        for(const s of sessions.List()||[])if(eligible(s)&&stages[s.id]===undefined){stages[s.id]=state(s);was[s.id]=!!s.busy}
        for(const s of sessions.List()||[]){
            if(!eligible(s))continue
            const k=norm(s.directory)
            if(seen[k]||archived[s.id]&&!index[k])continue
            seen[k]=true
            load(s,true)
        }
    }
    sessions.Changed.Connect(s=>{
        if(!eligible(s))return
        event(s)
        const ended=was[s.id]&&!s.busy
        was[s.id]=s.busy
        if(ended||s.busy||!index[norm(s.directory)])load(s,ended)
    })
    sessions.RoutedChanged.Connect(s=>{if(eligible(s))load(s,true);redraw()})
    task.defer(sync)
    setInterval(()=>{if(server.IsLocal()&&!store.Get().flat&&filter!=="archive")sync()},30000)
    ctx.AddSlot({id:"measure",at:"window.right",render:(view,props)=>{
        const h=Math.round(props.height||0)
        if(h&&h!==height){height=h;task.defer(redraw)}
        return null
    }})
    ctx.AddSlot({id:"objects",at:"sidebar.section",order:1,render:(view,props)=>{
        signal.Version()
        store.Version()
        if(!server.IsLocal())return null
        const all=collect()
        if(!all.length)return null
        const current=sessions.Routed(),id=current&&current.id
        const prefs=store.Get(),fold=prefs.fold||{}
        const press=f=>view.Handler(f)
        const change=key=>{const p=store.Get();store.Set({...p,fold:{...p.fold,[key]:!p.fold[key]}});redraw()}
        const small=(key,label,ico,f)=>ui.row({key,role:"button",label,help:label,w:24,h:25,radius:5,align:"center",justify:"center",hover:"surface-2",onPress:press(f)},[icon(ico,"text-weak",15)])
        const mini=(key,label,f,color="text-weak",chosen=false)=>ui.row({key,role:"button",label,h:23,px:5,radius:5,align:"center",hover:"surface-2",fill:chosen?"surface-2":undefined,onPress:press(f)},[txt(label,color,11,chosen)])
        const changeFilter=k=>{filter=filter===k?"all":k;if(filter==="archive")catalog();actions="";confirm="";redraw()}
        const header=ui.row({w:"full",align:"center",h:26,pl:6,gap:3},[
            txt(prefs.flat?"Дерево проектов":"Проекты","text-chrome",13,true),ui.spacer({grow:1}),
            mini("notify",prefs.quiet?"Тихо":"Сигналы",()=>{
                const p=store.Get();store.Set({...p,quiet:!p.quiet});redraw()
                if(!p.quiet)toast.Info("Сигналы контуров выключены")
                else if(current&&eligible(current))announce(current,"Уведомления включены")
                else toast.Info("Сигналы контуров включены")
            },prefs.quiet?"text-weak":"#63bcab"),
            small("mode",prefs.flat?"Сгруппировать по проектам":"Показать штатный список чатов",prefs.flat?"folder":"bullet-list",()=>{store.Set({...store.Get(),flat:!prefs.flat});if(prefs.flat)sync();redraw()})
        ])
        if(prefs.flat)return header
        const visible=all.filter(s=>!archived[s.id])
        const urgent=visible.filter(s=>alarm(state(s))),running=visible.filter(s=>state(s)==="В работе")
        const filtered=filter==="archive"?all.filter(s=>archived[s.id]):filter==="pins"?visible.filter(s=>pinned(s,prefs)):filter==="busy"?running:filter==="wait"?urgent:visible
        const groups=tree(filtered,index),rows=[]
        const select=(k,t,color)=>mini("filter-"+k,t,()=>changeFilter(k),filter===k?"text-chrome":color,filter===k)
        const filters=ui.row({w:"full",align:"center",justify:"between",gap:1},[
            select("all","Все"),select("pins","★ "+visible.filter(s=>pinned(s,prefs)).length,"#e7b458"),
            select("busy","▶ "+running.length,"#7abafa"),select("wait","! "+urgent.length,"#e59a68"),select("archive","Архив")
        ])
        if(filter!=="all")rows.push(ui.row({w:"full",pl:6,mt:5},[txt(({archive:"Архив",pins:"Закреплённые",wait:"Нужно внимание",busy:"В работе"})[filter]+"  ·  "+filtered.length,"text-weak",12)]))
        if(!groups.length)rows.push(ui.row({pad:8},[txt("Здесь пока нет чатов")]))
        if(issue)rows.push(txt("Нет свежих данных сервера","#e7b458",11))
        if(filter==="archive"&&more)rows.push(mini("older","Загрузить ещё",()=>catalog(true)))
        function addChat(s){
            const selected=s.id===id,isPin=pinned(s,prefs),z=state(s),isArchived=!!archived[s.id]
            const label=s.title||"Без названия",key="chat-"+s.id
            const mark=alarm(z)?"#f0ae61":s.busy?"#73baff":z?"#58cbb7":"text-weak"
            const visibleStatus=!isArchived&&(alarm(z)||s.busy)
            const parts=[ui.text(label,{size:12,color:"text-chrome",weight:selected?"medium":"regular",wrap:true,maxLines:2,minW:0,shrink:true})]
            if(visibleStatus)parts.push(txt(z,mark,11,true))
            const cells=[isPin?txt("★","#ecbc61",11):ui.box({w:5,h:5,radius:3,fill:mark}),ui.col({grow:1,minW:0,shrink:true,gap:2},parts)]
            const open=()=>{if(isArchived){actions=actions===s.id?"":s.id;redraw()}else tabs.Open({sessionId:s.id,server:s.serverId,focus:true})}
            rows.push(ui.row({w:"full",pl:24,radius:6,fill:selected?"surface-2":undefined,align:"center"},[
                ui.row({key,grow:1,minW:0,py:6,pl:5,gap:6,align:"center",radius:5,hover:"surface-hover",role:"button",label,help:label+(z?" · "+z:""),onPress:press(open)},cells),
                small("actions-"+s.id,"Действия · "+label,"outline-dots",()=>{actions=actions===s.id?"":s.id;confirm="";redraw()})
            ]))
            if(actions===s.id){
                const act=[]
                if(!isArchived&&confirm!==s.id)act.push(mini("pin-"+s.id,isPin?"Открепить":"Закрепить",()=>pin(s),"#ecbc61"))
                if(confirm===s.id)act.push(mini("cancel-"+s.id,"Отмена",()=>{confirm="";redraw()}))
                if(isArchived||(!s.busy&&!["waiting-permission","waiting-question"].includes(s.status)))
                    act.push(mini("archive-"+s.id,working===s.id?"Обновляю…":isArchived?"Вернуть из архива":confirm===s.id?"Подтвердить":"В архив",()=>archive(s,!isArchived),isArchived?"#60cabb":"text-chrome"))
                rows.push(ui.row({w:"full",align:"center",pl:23,gap:2},act))
            }
        }
        for(const g of groups){
            const c=g.name==="opencode-agr"?"#77b5f8":"#58cbb7"
            const k=filter==="all"?g.k:filter+"/"+g.k,closed=!!fold[k]
            const group=ui.row({key:"root-"+g.name,grow:1,minW:0,h:30,align:"center",gap:6,pl:5,radius:6,hover:"surface-2",role:"button",label:g.name,help:g.dir,onPress:press(()=>change(k))},[
                icon(closed?"chevron-right":"chevron-down","text-weak",12),icon("code",c,16),txt(g.name,"text-chrome",14,true)
            ])
            rows.push(ui.row({w:"full",align:"center",mt:5},[group,small("new-"+g.name,"Новый чат в "+g.name,"plus",()=>tabs.Open({directory:g.dir,focus:true}))]))
            if(closed)continue
            for(const f of g.folders){
                const project=f.project,fkey=k+"/"+project
                const name=project?title(project):"Без проекта"
                const contains=f.sessions.some(s=>s.id===id)
                const folded=fold[fkey]===undefined?filter==="all"&&!project&&!contains&&g.folders.length>1:!!fold[fkey]
                const toggle=()=>{const p=store.Get();store.Set({...p,fold:{...p.fold,[fkey]:!folded}});redraw()}
                const groupRow=ui.row({key:"folder-"+fkey,grow:1,minW:0,h:29,pl:15,gap:5,align:"center",radius:5,hover:"surface-2",role:"button",label:name,help:project||"Чаты без подтверждённого объекта",onPress:press(toggle)},[
                    icon(folded?"chevron-right":"chevron-down","text-weak",11),icon("folder",project?c:"text-weak",14),txt(name,project?"text-chrome":"text-weak",12,true),ui.spacer({grow:1}),txt(String(f.sessions.length),"text-weak",11)
                ])
                const head=[groupRow]
                if(project&&contains&&filter!=="archive")head.push(small("passport-"+fkey,"Паспорт и память объекта","file-document",()=>{
                    layout.OpenPanel("contour-panel:object")
                }))
                if(project&&filter!=="archive")head.push(small("draft-"+fkey,"Новый чат по объекту "+name,"plus",()=>layout.OpenDraft({directory:g.dir,prompt:"Проект «"+project+"». "})))
                rows.push(ui.row({w:"full",align:"center",pr:project?0:8},head))
                if(folded)continue
                for(const s of f.sessions.slice().sort((a,b)=>Number(pinned(b,prefs))-Number(pinned(a,prefs))))addChat(s)
            }
        }
        const h=Math.max(130,(height||590)-151)
        return ui.col({w:"full",h,shrink:false},[header,filters,ui.col({w:"full",grow:1,minH:0,shrink:true,scrollY:true,clip:true},rows)])

    }})
})

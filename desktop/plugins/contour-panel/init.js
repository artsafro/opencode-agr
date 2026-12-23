const plugin = require("@opencode/plugin");
const ui = require("@opencode/ui");

const names = {agrcore:"AGR Pilot", agrtools:"AGR Tools", maxdev:"3ds Max · основной", maxviz:"Max Ultra · резерв", mnemos:"Mnemos", blender:"Blender", autocad:"AutoCAD", revit:"Revit", rizomuv:"RizomUV", workspace:"Проекты и задания"};
const pathKey = x => String(x || "").replace(/\\/g,"/").replace(/\/+$/,"").toLowerCase();
const num = x => x == null ? "—" : String(Math.round(x)).replace(/\B(?=(\d{3})+(?!\d))/g," ");
const text = (value, color="text-weak", size=12) => ui.text(String(value),{size,color,wrap:true, minW:0,shrink:true});
const heading = x => ui.text(x,{size:13,weight:"medium",color:"text-chrome"});
const line = (left,right,color="text-chrome") => ui.row({w:"full",align:"center",justify:"between",gap:8},[text(left),text(right,color)]);
const section = rows => ui.col({w:"full",gap:7,pad:12,radius:9,fill:"surface-1",border:"border-weak",borderWidth:1,shrink:false},rows);
const button = (key,label,action) => ui.button({key,text:label,variant:"neutral",size:"small",onPress:action});

const {split,pct,crop,preview,digest,status}=require("./metrics")
const blue="#79baff",mint="#58cbb7",amber="#edb15a",red="#f48982"
const tiny=(s,c="text-weak")=>ui.text(String(s),{color:c,size:11,minW:0,wrap:true,shrink:true})
const elapsed=secs=>{secs=Math.max(0,Math.floor(secs));return secs<60?secs+" с":Math.floor(secs/60)+" мин "+secs%60+" с"}
function stamp(ms,system){
    if(!ms)return "—"
    const d=new Date(ms+(system?system.UtcOffset(ms)*1000:0)),two=n=>n<10?"0"+n:String(n)
    return two(d.getDate())+"."+two(d.getMonth()+1)+"  "+two(d.getHours())+":"+two(d.getMinutes())
}
const panelRow=(key,label,handler,parts)=>ui.col({key,role:"button",label,w:"full",shrink:false,py:6,px:5,gap:4,radius:6,hover:"surface-hover",onPress:handler},parts)
const track=(value,total,color)=>ui.row({w:"full",h:6,clip:true,radius:3,fill:"surface-2"},[
    ui.box({grow:Math.max(.001,Math.min(value,total)),h:6,fill:color}),ui.spacer({grow:Math.max(.001,total-value)})])
const sub=(view,key,label,isOn,fn)=>ui.row({key,role:"button",label,grow:1,px:4,h:28,radius:6,align:"center",justify:"center",hover:"surface-hover",fill:isOn?"surface-2":undefined,onPress:view.Handler(fn)},[
    ui.text(label,{size:12,weight:isOn?"medium":"regular",color:isOn?"text-chrome":"text-weak",wrap:false,truncate:true,shrink:true,minW:0})])
function contextRows(rows,u,s,model){
    const w=u.window||{},used=w.measured,limit=w.limit
    const summary=[line(s.agent||"Агент",w.model?.id||s.usageModelId||"Без замера")]
    if(limit&&used!=null){
        const ratio=pct(used,limit)
        summary.push(line("Занято  ·  "+ratio+" %",num(used)+" / "+num(limit)),track(used,limit,ratio>=80?amber:mint),
            line("Свободно",num(Math.max(0,limit-used))+" ток.",mint))
        if(w.compactionTrigger)summary.push(line("До автосжатия",num(Math.max(0,w.compactionTrigger-used))+" ток."))
    }else summary.push(text("Замер появится после ответа модели."))
    if(u.compactionCount)summary.push(line("Сжатий в чате",String(u.compactionCount)))
    rows.push(section(summary))
    const {parts,sum}=split(u)
    if(sum){
        const detail=[heading("Состав контекста"),tiny("Оценка по категориям  ·  "+num(sum)+" ток."),
            ui.row({w:"full",h:9,gap:1,clip:true,radius:3},parts.map(b=>ui.box({grow:b.tokens,h:9,fill:b.color})))]
        for(const p of parts)detail.push(ui.row({w:"full",gap:6,align:"center"},[ui.box({w:7,h:7,fill:p.color,radius:3}),text(p.title,"text-chrome"),ui.spacer({grow:1}),text(num(p.tokens)+"  ·  "+(pct(p.tokens,sum)||"<0,1")+" %",p.color)]))
        detail.push(tiny("Доли от суммы категорий. Замер модели выше может отличаться из-за способа подсчёта."))
        rows.push(section(detail))
    }
    const cost=[heading("Производительность")]
    if(s.cost!=null)cost.push(line("Стоимость чата","$"+Number(s.cost).toFixed(3)))
    if(model){
        cost.push(line("До первого токена",model.wait.toFixed(1)+" с"))
        if(model.speed)cost.push(line("Вывод последнего шага","≈ "+model.speed+" ток/с"))
    }
    const cache=u.cache?.last
    if(cache&&cache.input+cache.cacheRead+cache.cacheWrite>0)
        cost.push(line("Из кеша на последнем шаге",pct(cache.cacheRead,cache.input+cache.cacheRead+cache.cacheWrite)+" %"))
    if(cost.length>1)rows.push(section(cost))
}
const studioModule=require("./studio")
function monitor(ctx,env){
    const {Sessions,Server,Layout,Workspace,changed,eligible}=env
    const system=ctx.GetService("System"),timeline=ctx.GetService("Timeline"),toast=ctx.GetService("Toast")
    let active="",feed=digest([]),more="",loading=false,err="",serial=0,signalAt=0,opAt=0
    let updated=0,job=null,op=null,busy=false,olderRows=[],opKey="",version=0,page="now",scope="all",lastRender=0
    const makeStudio=go=>studioModule.controller(ctx,{ui,sub,section,line,heading,text,tiny,button,panelRow,stamp,preview,elapsed,blue,amber,mint,red,changed,
        go,spawn:f=>task.defer(()=>task.spawn(f))})
    const studio=makeStudio(k=>{page=k;changed.Fire()})
    let objectPage="passport"
    const objectView=makeStudio(k=>{objectPage=k;changed.Fire()})
    ctx.AddPanel({id:"object",title:"Объект",icon:"file-document",launcher:false,
        onFocus:()=>{objectPage="passport";objectView.refresh(objectPage);changed.Fire()},
        render:(view,props)=>{
            changed.Version()
            const s=Sessions.Routed(),items=[]
            if(!eligible(s)||props.sessionId&&props.sessionId!==s.id)return text("Откройте чат объекта.")
            objectView.render(view,s,objectPage,items,props.width)
            return ui.col({w:"full",h:"full",pad:12,gap:9},[
                ui.row({w:"full",gap:3},[...([["passport","Паспорт"],["files","Файлы"],["gallery","Галерея"]].map(([k,n])=>sub(view,"obj-"+k,n,objectPage===k,()=>{objectPage=k;changed.Fire()}))),
                    button("obj-sync","Обновить",view.Handler(()=>objectView.refresh(objectPage)))]),
                ui.col({key:"object-body-"+objectPage+s.id,w:"full",grow:1,minH:0,shrink:true,scrollY:true,gap:9},items)])
        }})
    function reset(s){
        active=eligible(s)?s.id:"";serial++;feed=digest([]);more="";olderRows=[];job=null;op=null
        opKey="";opAt=0;signalAt=0;loading=false;err="";updated=0;version=s?.messagesVersion||0;busy=!!s?.busy
        scope="all";page="now";changed.Fire()
    }
    function visible(){
        try{return ["selected","visible"].includes(Layout.PanelState("main",active))}catch{return Date.now()-lastRender<8000}
    }
    async function read(path){
        try{return JSON.parse((await Workspace.ReadFileAsync(path)).text)}catch{return null}
    }
    function refresh(older=false){
        const s=Sessions.Routed()
        if(!eligible(s)||s.id!==active||loading||older&&!more)return
        const run=serial
        loading=true
        task.spawn(async()=>{
            try{
                const path="/api/session/"+Server.EncodeUri(s.id)+"/message?"+(older?"limit=60&cursor="+Server.EncodeUri(more):"limit=32&order=desc")
                const res=await Server.RequestAsync("GET",path,undefined,{timeout:10})
                if(run!==serial)return
                if(!res.ok||!Array.isArray(res.json?.data))throw Error()
                const data=digest(res.json.data)
                if(older)olderRows=olderRows.concat(data.rows)
                else{
                    if(feed.last!==data.last&&olderRows.length)olderRows=[]
                    feed=data
                    const a=await read(".opencode/progress/"+s.id+".json")
                    if(run!==serial)return
                    job=a?.sid===s.id&&a.schema===1?a:null
                    op=null
                    if(job?.operationStart&&s.busy&&/^(projects\/[^/\\]+\/)?jobs\/[^/\\]+\/work\/oc-progress\.json$/.test(job.op)&&!job.op.includes("..")){
                        const counter=await read(job.op)
                        if(run!==serial)return
                        if(counter?.tool===job.operation&&counter.phase==="running"&&counter.counter_age_s<30&&counter.total>0&&Math.abs((Date.now()-job.operationStart)/1000-counter.elapsed_s)<12){
                            op=counter
                            const k=job.operationStart+"/"+op.done
                            if(k!==opKey){opAt=Date.now()-counter.counter_age_s*1000;opKey=k}
                        }
                    }
                    updated=Date.now()
                }
                if(older||!olderRows.length)more=res.json.data.length===(older?60:32)?res.json.cursor?.next||"":""
                err=""
            }catch{if(run===serial)err="Не удалось обновить ленту. Показаны последние полученные данные."}
            finally{if(run===serial){loading=false;changed.Fire()}}
        })
    }
    Sessions.RoutedChanged.Connect(s=>{reset(s);if(active&&visible())refresh()})
    Sessions.Changed.Connect(s=>{
        if(!s||active!==s.id)return
        if(busy!==!!s.busy||version!==s.messagesVersion)signalAt=Date.now()
        const transition=busy!==!!s.busy
        busy=!!s.busy;version=s.messagesVersion
        if(transition&&visible()){refresh();task.delay(1,()=>{if(active===s.id&&visible())refresh()})}
    })
    reset(Sessions.Routed())
    setInterval(()=>{
        if(!active||!visible())return
        studio.tick(page)
        if(busy||!updated){if(Date.now()-updated>=3500)refresh();changed.Fire()}
    },2000)
    function jump(s,id){if(!timeline.ScrollToMessage(s.id,id,{highlight:true}))toast.Info("Не удалось перейти к сообщению")}
    function activity(view,s,rows){
        const now=Date.now(),live=status(s,feed,now,signalAt,opAt)
        const card=[line("Состояние",live.heading,live.color)]
        if(live.current)card.push(text(live.current.title,"text-chrome",13),line("Длительность",elapsed((now-live.current.at)/1000)))
        if(s.busy&&live.since)card.push(line("Последний сигнал",elapsed(live.silent)+" назад"))
        if(live.stale)card.push(text("Более минуты нет новых данных. Проверьте окно приложения и журнал до повторного запуска.",amber))
        if(job){
            if(job.job)card.push(tiny("Задание  ·  "+job.job))
            if(job.phase==="production"&&job.stage)card.push(line("Этап",crop(job.stage,40)))
            else if(!s.busy)card.push(line("Результат",job.phase==="accepted"?"Принят":"Проверен",mint))
        }
        if(op&&s.busy)card.push(line("Обработано",num(op.done)+" / "+num(op.total)),track(op.done,op.total,mint))
        if(err)card.push(text(err,amber))
        rows.push(section(card))
        const calls=feed.calls,failed=calls.filter(c=>c.failed)
        rows.push(line("Последние вызовы",failed.length?"Ошибок  ·  "+failed.length:"Всего  "+calls.length,failed.length?amber:"text-weak"))
        if(!calls.length)rows.push(text(!updated&&!err?"Читаю события…":"В последних сообщениях нет вызовов инструментов."))
        for(const [i,c] of calls.slice(0,16).entries()){
            const color=c.failed?red:c.active?amber:mint
            const title=(c.failed?"×  ":c.active?"●  ":"✓  ")+c.title
            const duration=c.end?c.end-c.at:s.busy&&c.active?now-c.at:null
            const parts=[text(title,color,12),line(stamp(c.at,system),duration===null?"Нет ответа":duration<1000?Math.max(0,duration)+" мс":elapsed(duration/1000))]
            if(c.note)parts.push(tiny(c.note))
            rows.push(panelRow("event-"+i,title,view.Handler(()=>jump(s,c.id)),parts))
        }
        if(updated)rows.push(tiny("Последние 32 сообщения. Нажмите вызов для перехода в чат."))
    }
    function history(view,s,rows){
        rows.push(ui.row({w:"full",gap:4},[["all","Все"],["point","Точки"],["error","Ошибки"]].map(([k,n])=>
            sub(view,"scope-"+k,n,scope===k,()=>{scope=k;changed.Fire()}))))
        const seen={},entries=[]
        for(const item of feed.rows.concat(olderRows)){
            const key=item.id+"-"+item.kind+"-"+(item.uid||"")
            if(seen[key])continue
            seen[key]=true
            if(item.kind==="prompt")seen[item.id]=true
            entries.push(item)
        }
        for(const turn of timeline.Turns(s.id)||[]){
            if(turn.role==="user"&&turn.messageId&&!seen[turn.messageId])entries.push({id:turn.messageId,at:turn.timestamp,title:preview(turn.text,142)||"Запрос",kind:"prompt"})
        }
        const filtered=entries.filter(x=>scope==="all"||x.kind===scope).sort((x,y)=>y.at-x.at)
        if(err)rows.push(text(err,amber))
        if(!filtered.length)rows.push(text(loading?"Загрузка…":"В загруженной истории нет таких событий."))
        const names={point:"Этап",reply:"Ответ",prompt:"Вы",error:"Ошибка"}
        const colors={point:mint,reply:"text-weak",prompt:blue,error:red}
        if(more)rows.push(button("earlier",loading?"Загрузка…":"Загрузить более ранние события",view.Handler(()=>refresh(true))))
        if(filtered.length)rows.push(tiny("Нажмите событие для перехода к сообщению."))
        for(const [i,item] of filtered.entries()){
            const parts=[line(stamp(item.at,system),names[item.kind],colors[item.kind]),text(item.title,"text-chrome")]
            if(item.detail||item.note)parts.push(tiny(item.detail||item.note))
            if(item.cp)parts.push(tiny(item.cp,mint))
            rows.push(panelRow("point-"+i,item.title,view.Handler(()=>jump(s,item.id)),parts))
            if(item.cp)rows.push(button("resume-"+i,"Подготовить /takeover",view.Handler(()=>Layout.OpenDraft({directory:s.directory,prompt:"/takeover "+item.cp}))))
        }
    }
    return {
        refresh:()=>{refresh();studio.refresh(page)},
        show:k=>{page=k;changed.Fire()},
        page:()=>page,
        model:()=>feed.model,
        nav(view,s,rows,width){
            lastRender=Date.now()
            if(s.id!==active||(!updated&&!loading&&!err))task.defer(()=>{if(s.id!==active)reset(Sessions.Routed());refresh()})
            for(const tabs of [
                [["now","Сейчас"],["history","История"],["context","Контекст"],["tools","MCP"]],
                [["files","Файлы"],["gallery","Галерея"],["passport","Паспорт"],["agents","Агенты"]]
            ])rows.push(ui.row({w:"full",align:"center",gap:2},tabs.map(([k,n])=>sub(view,"panel-"+k,n,page===k,()=>{
                page=k;changed.Fire();if(Date.now()-updated>5000)refresh()
            }))))
            studio.render(view,s,page,rows,width)
            if(page==="now")activity(view,s,rows)
            if(page==="history")history(view,s,rows)
        }
    }
}

module.exports=plugin.defineWindow(ctx=>{
    const Sessions=ctx.GetService("Sessions"), Server=ctx.GetService("Server"), Layout=ctx.GetService("Layout");
    const Workspace=ctx.GetService("Workspace"), changed=ctx.CreateSignal();
    const eligible=s=>s && Server.IsLocal() && /\/opencode-(agr|maxviz)$/.test(pathKey(s.directory));
    const dash=monitor(ctx,{Sessions,Server,Layout,Workspace,changed,eligible})
    let meta=null, pending="", serial=0, epoch=0, expanded="";
    function refresh(s) {
        if (!eligible(s)) return;
        const token=++serial;
        pending=s.id;
        task.spawn(async()=>{
            let result=null;
            try {
                const data=await Workspace.ReadFileAsync(".opencode/contour-state.json");
                const candidate=JSON.parse(data.text);
                if(pathKey(candidate.directory)===pathKey(s.directory)) result=candidate;
            } catch(e) {}
            if(token!==serial) return;
            meta=result;
            pending="";
            changed.Fire();
        });
    }
    function open(){
        const s=Sessions.Routed();
        if(!eligible(s)) return;
        refresh(s);
        Layout.OpenPanel("main");dash.refresh();
    }
    Sessions.RoutedChanged.Connect(s=>{serial++;meta=null;expanded="";refresh(s);});
    Sessions.Changed.Connect(s=>{
        const active=Sessions.Routed();
        if(s && !s.busy && active && active.id===s.id && pending!==s.id) refresh(active);
    });
    refresh(Sessions.Routed());
    const hidden=()=>!eligible(Sessions.Routed());
    ctx.AddCommand({id:"panel",title:"Контур • папка, репозиторий и MCP",slash:{name:"contour"},requiresSession:true,hidden,run:open});
    ctx.AddCommand({id:"passport",title:"Контур • паспорт и память объекта",requiresSession:true,hidden,
        run:()=>{dash.show("passport");open()}})
    ctx.AddCommand({id:"clear",title:"Чистый чат в этой папке",description:"Предыдущий чат останется в истории",slash:{name:"clear"},requiresSession:true,hidden,
        run:()=>{const s=Sessions.Routed();if(eligible(s)) Layout.NewDraft(s.directory);}});
    ctx.AddSlot({id:"entry",at:"session.header",order:8,render:(view,props)=>{
        const s=Sessions.Routed();
        if(!eligible(s) || (props.sessionId && props.sessionId!==s.id))return null;
        return button("contour-open",props.compact?"◫":"Контур",view.Handler(open));
    }});
    ctx.AddPanel({id:"main",title:"Контур",description:"Рабочая папка и инструменты",icon:"status",
        render:(view,props)=>{
            changed.Version();
            const s=Sessions.Routed();
            if(!eligible(s) || (props.sessionId && props.sessionId!==s.id))return text("Откройте чат AGR или MaxViz.");
            const info=meta && pathKey(meta.directory)===pathKey(s.directory)?meta:null;
            const key=s.id+":"+(s.busy?Math.floor(Date.now()/15000):s.messagesVersion)+":"+epoch;
            const rows=[];
            rows.push(ui.row({w:"full",gap:6,justify:"between",align:"center"},[
                heading(pathKey(s.directory).endsWith("-agr")?"AGR  /  Цифровые двойники":"MaxViz  /  Визуализация"),
                button("contour-sync","Обновить",view.Handler(()=>{epoch++;refresh(s);dash.refresh();changed.Fire();}))
            ]));
            dash.nav(view,s,rows,props.width)
            if(dash.page()==="context"||dash.page()==="tools"){
                const stat=Server.Resource("/api/experimental/session/"+s.id+"/context/usage",key);
                const list=dash.page()==="tools"?Server.Resource("/api/mcp?location%5Bdirectory%5D="+Server.EncodeUri(s.directory),key):{};
                const u=stat.json && stat.json.data, servers=list.json && list.json.data;
                const tools=u && u.prompt && u.prompt.tools || [];
                if(dash.page()==="context"){
                    contextRows(rows,u||{},s,dash.model())
                    rows.push(button("contour-ledger","Открыть подробный состав",view.Handler(()=>Layout.OpenPanel("context:main"))))
                }else{
                    const ref=[heading("Рабочая папка"),text(s.directory)];
                    if(info && info.repository){
                        const repo=info.repository;
                        ref.push(heading(repo.name),text(repo.path),line(repo.branch,(repo.head || "—").slice(0,8)));
                        ref.push(text("Проверено "+info.checked.replace("T"," ").slice(0,16),"text-muted",11));
                    } else ref.push(text(pending?"Чтение…":"Метаданные недоступны. Нажмите «Обновить»."));
                    rows.push(section(ref));
                    const used={};
                    for(const bucket of (u && u.buckets || [])){
                        for(const item of (bucket.items || [])){
                            const name=item.ref && item.ref.toolName;
                            if(name)used[name]=(used[name]||0)+1;
                        }
                    }
                    const mcp=[heading("MCP  /  каталог контекста")];
                    if(Array.isArray(servers)){
                        for(const server of servers){
                            const id=server.name, state=server.status && server.status.status;
                            const catalog=tools.filter(t=>t.label && t.label.indexOf(id+"_")===0);
                            const active=Object.keys(used).filter(n=>n.indexOf(id+"_")===0);
                            const ok=state==="connected";
                            const count=catalog.length?String(catalog.length):"—";
                            mcp.push(ui.row({role:"button",key:"mcp-"+id,w:"full",align:"center",gap:6,justify:"between",radius:4,py:3,hover:"surface-hover",
                                onPress:view.Handler(()=>{expanded=expanded===id?"":id;changed.Fire();})},[
                                text((ok?"●  ":"○  ")+(names[id]||id),ok?"#45bda4":"status-warning"),
                                text((ok?count+" в каталоге":state||"нет статуса")+(expanded===id?"   −":"   +"))
                            ]));
                            if(active.length)mcp.push(text(active.map(n=>n+" ×"+used[n]).join("  ·  "),"text-chrome",11));
                            if(expanded===id)mcp.push(text(catalog.map(t=>t.label).join("\n")||"Нет данных в этом контексте.","text-muted",11));
                        }
                    } else mcp.push(text("Статусы MCP пока недоступны."));
                    mcp.push(text("●  Подключение к MCP. Ниже сервера видны вызовы в контексте. Нажмите строку для списка.","text-muted",11));
                    rows.push(section(mcp));
                    const last=info && info.last;
                    const history=[heading("Последняя точка контура")];
                    if(last)history.push(text(last.time.slice(0,16).replace("T"," ")+"  ·  "+(last.job||last.project||last.kind)),text(last.goal,"text-chrome"),text("Далее • "+last.next_step),text("/takeover "+last.id));
                    else history.push(text(info?"Точек пока нет":"Нет данных"));
                    history.push(text("/goal   ·   /checkpoint   ·   /handover   ·   /clear"));
                    rows.push(section(history));

                }
            }
            const fixed=dash.page()==="history"?4:3
            return ui.col({w:"full",h:"full",pad:12,gap:9},[
                ...rows.slice(0,fixed),
                ui.col({key:"contour-content-"+dash.page()+"-"+s.id,w:"full",grow:1,minH:0,shrink:true,scrollY:true,gap:9},rows.slice(fixed))
            ]);
        }
    });
});

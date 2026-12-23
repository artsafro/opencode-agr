const plugin = require("@opencode/plugin");
const ui = require("@opencode/ui");

const names = {agrcore:"AGR Pilot", agrtools:"AGR Tools", maxviz:"3ds Max", blender:"Blender", autocad:"AutoCAD", revit:"Revit", rizomuv:"RizomUV", workspace:"Проекты и задания"};
const pathKey = x => String(x || "").replace(/\\/g,"/").replace(/\/+$/,"").toLowerCase();
const num = x => x == null ? "—" : String(Math.round(x)).replace(/\B(?=(\d{3})+(?!\d))/g," ");
const text = (value, color="text-weak", size=12) => ui.text(String(value),{size,color,wrap:true, minW:0,shrink:true});
const heading = x => ui.text(x,{size:13,weight:"medium",color:"text-chrome"});
const line = (left,right,color="text-chrome") => ui.row({w:"full",align:"center",justify:"between",gap:8},[text(left),text(right,color)]);
const section = rows => ui.col({w:"full",gap:7,pad:12,radius:9,fill:"surface-1",border:"border-weak",borderWidth:1,shrink:false},rows);
const button = (key,label,action) => ui.button({key,text:label,variant:"neutral",size:"small",onPress:action});

module.exports=plugin.defineWindow(ctx=>{
    const Sessions=ctx.GetService("Sessions"), Server=ctx.GetService("Server"), Layout=ctx.GetService("Layout");
    const Workspace=ctx.GetService("Workspace"), changed=ctx.CreateSignal();
    const eligible=s=>s && Server.IsLocal() && /\/opencode-(agr|maxviz)$/.test(pathKey(s.directory));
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
        Layout.OpenPanel("main");
    }
    Sessions.RoutedChanged.Connect(s=>{serial++;meta=null;expanded="";refresh(s);});
    Sessions.Changed.Connect(s=>{
        const active=Sessions.Routed();
        if(s && !s.busy && active && active.id===s.id && pending!==s.id) refresh(active);
    });
    refresh(Sessions.Routed());
    const hidden=()=>!eligible(Sessions.Routed());
    ctx.AddCommand({id:"panel",title:"Контур • папка, репозиторий и MCP",slash:{name:"contour"},requiresSession:true,hidden,run:open});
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
            const key=s.id+":"+s.messagesVersion+":"+epoch;
            const stat=Server.Resource("/api/experimental/session/"+s.id+"/context/usage",key);
            const list=Server.Resource("/api/mcp?location%5Bdirectory%5D="+Server.EncodeUri(s.directory),key);
            const u=stat.json && stat.json.data, servers=list.json && list.json.data;
            const w=u && u.window || {}, tools=u && u.prompt && u.prompt.tools || [];
            const rows=[];
            rows.push(ui.row({w:"full",gap:6,justify:"between",align:"center"},[
                heading(pathKey(s.directory).endsWith("-agr")?"AGR  /  Цифровые двойники":"MaxViz  /  Визуализация"),
                button("contour-sync","Обновить",view.Handler(()=>{epoch++;refresh(s);changed.Fire();}))
            ]));
            const pct=w.limit && w.measured!=null ? 100*w.measured/w.limit : null;
            const top=[line(s.agent || "Агент",w.model && w.model.id || s.usageModelId || "Без замера")];
            if(pct!=null){
                top.push(line("Контекст  ·  "+Math.round(pct*10)/10+" %",num(w.measured)+" / "+num(w.limit)));
                top.push(ui.row({w:"full",h:6,radius:3,clip:true,fill:"surface-2"},[
                    ui.box({grow:Math.max(0.01,pct),h:6,fill:pct<80?"#40bfa5":"#e5ac4a"}),
                    ui.spacer({grow:Math.max(0.01,100-pct)})]));
                if(w.compactionTrigger) top.push(line("До автосжатия",num(Math.max(0,w.compactionTrigger-w.measured))+" ток."));
            } else top.push(text("Расход появится после ответа модели."));
            top.push(button("contour-ledger","Состав контекста",view.Handler(()=>Layout.OpenPanel("context:main"))));
            rows.push(section(top));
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
            return ui.col({key:"contour-content",w:"full",h:"full",scrollY:true,pad:14,gap:12},rows);
        }
    });
});


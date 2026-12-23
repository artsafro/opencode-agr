// Local read-only project views. Never treat a passport, a chat or an MCP path as a filesystem capability.
const segment=x=>typeof x==="string"&&x.length>0&&x!=="."&&x!==".."&&!/[\/\\:\x00-\x1f]/.test(x)&&!/[. ]$/.test(x)
const idOK=x=>typeof x==="string"&&/^[a-zа-яё][a-zа-яё0-9_-]{0,63}$/i.test(x)
const pathOK=x=>typeof x==="string"&&/^(projects|jobs|previews|inputs|checkpoints)(\/|$)/.test(x)&&x.split("/").every(segment)
const photo=x=>/\.(?:png|jpeg|jpg|webp|gif)$/i.test(x)
const dataFile=x=>/\.(?:md|json|jsonl|py|txt|ms|mcr|csv|log|ini|xml|geojson|js|ts|toml|yaml|yml|pdf)$/i.test(x)
const stage={production:"В работе",verified:"Проверено",accepted:"Принято"}
const when=x=>typeof x==="string"?Date.parse(x)||0:Number(x)||0
const collection=x=>Array.isArray(x)?x:[]
const bytes=n=>n>1048575?(n/1048576).toFixed(1)+" МБ":n>1023?Math.ceil(n/1024)+" КБ":n+" Б"
const cpId=x=>/^cp-\d{8}T\d{12}Z-[a-f0-9]{8}$/.test(x)
const newest=(a,b)=>b.modified-a.modified
const tidy=x=>String(x||"").replace(/\\/g,"/").replace(/\/+$/,"").toLowerCase()
const basename=x=>x.split("/").pop()
const internal=x=>x.startsWith(".")||/^(?:desktop\.ini|thumbs\.db|node_modules|__pycache__)$/i.test(x)
const rootPaths=["projects","jobs","previews","inputs","checkpoints"]
const labels={projects:"Объекты",jobs:"Задания",previews:"Превью",inputs:"Исходники",checkpoints:"Чекпоинты",scene:"Сцены",work:"Рабочие файлы",inbox:"Исходники",exports:"Выгрузка",versions:"Версии",scripts:"Скрипты",accepted:"Принято",reports:"Отчёты",delivery:"Выдача",references:"Референсы"}
function descendants(s,all){
    const index=new Map(),seen=new Set([s.id]),out=[]
    for(const a of all){
        if(!a.parentId||tidy(a.directory)!==tidy(s.directory)||a.serverId&&a.serverId!==s.serverId)continue
        if(!index.has(a.parentId))index.set(a.parentId,[])
        index.get(a.parentId).push(a)
    }
    function walk(id,level){
        if(level>16)return
        for(const a of (index.get(id)||[]).sort((a,b)=>Number(!!b.busy)-Number(!!a.busy)||(b.updated||0)-(a.updated||0))){
            if(seen.has(a.id))continue
            seen.add(a.id);out.push({...a,level});walk(a.id,level+1)
        }
    }
    walk(s.id,1)
    return out
}
function controller(ctx,helpers){
    const {ui,sub,section,line,heading,text,tiny,button,panelRow,stamp,preview,elapsed,blue,amber,mint,red,changed,go,spawn}=helpers
    const service=n=>ctx.GetService(n),ws=service("Workspace"),sessions=service("Sessions"),server=service("Server")
    const system=service("System"),toast=service("Toast"),images=service("Images")
    const row=items=>ui.row({w:"full",gap:5,align:"center"},items)
    const date=ms=>stamp(when(ms),system)
    const same=s=>s?.id===sessions.Routed()?.id&&tidy(s?.directory)===tidy(sessions.Routed()?.directory)
    let current=null
    function blank(s){
        return {s,mode:tidy(s.directory).endsWith("-agr")?"AGR":"MaxViz",project:"",picking:false,jobs:[],cards:[],active:"",fileRoot:"",folder:"",
            files:[],recent:false,offset:0,shots:[],selected:"",compare:"",pair:false,album:"",memory:false,expanded:"",busy:false,version:0,
            limit:16,agents:[],clock:0,menu:false,unavailable:false,activity:[],cut:false,loaded:"",page:""}
    }
    function valid(x){return current===x&&same(x.s)}
    function check(x){if(current?.s!==x.s||current.version!==x.version||!same(x.s))throw Error("route")}
    function invalidate(){current=null}
    sessions.RoutedChanged.Connect(invalidate)
    async function json(x,path){
        check(x)
        try{
            const file=await ws.ReadFileAsync(path)
            if(file?.text?.length<524288)return JSON.parse(file.text.replace(/^\uFEFF/,""))
        }catch{}
        return null
    }
    async function list(x,dir,strict=false){
        if(!pathOK(dir))return []
        check(x)
        try{
            return (await ws.ListDirAsync(dir)).filter(f=>segment(f.name)&&!internal(f.name)).map(f=>({...f,path:dir+"/"+f.name}))
        }catch{if(strict)throw Error("list");return []}
    }
    async function get(x,url){
        check(x)
        try{const r=await server.RequestAsync("GET",url,undefined,{timeout:8});if(r.ok)return r.json}catch{}
        return null
    }
    async function batches(items,fn){
        const result=[]
        for(let i=0;i<items.length;i+=6)result.push(...await Promise.all(items.slice(i,i+6).map(fn)))
        return result
    }
    async function index(x){
        const [links,prog,dirs]=await Promise.all([json(x,".opencode/project-chats.json"),json(x,".opencode/progress/"+x.s.id+".json"),list(x,"projects",true)])
        x.projects=dirs.filter(d=>d.isDir&&idOK(d.name)).sort(newest).map(d=>d.name)
        x.bound=links?.schema===1&&links.contour===basename(tidy(x.s.directory))&&links.links?.[x.s.id]||""
        const op=prog?.schema===1&&prog.sid===x.s.id&&pathOK(prog.op)?prog.op.split("/"):[]
        x.active="";x.phase=prog?.phase
        if(op.length===6&&op[0]==="projects"&&op[2]==="jobs"&&op[3]===prog.job){x.bound=op[1];x.active=op[3]}
        if(!x.projects.includes(x.bound))x.bound=""
        if(!x.projects.includes(x.project)&&!(x.force&&!x.project))x.project=x.bound
        x.root=x.project?"projects/"+x.project:""
        x.fileRoot=x.root
        if(!x.folder||x.folder.startsWith("projects/")&&x.folder!==x.root&&!x.folder.startsWith(x.root+"/"))x.folder=x.root
        const base=x.root?x.root+"/jobs":"jobs"
        x.object=x.root?await json(x,x.root+"/workspace.json"):null
        const dirs2=(await list(x,base)).filter(f=>f.isDir&&idOK(f.name)).sort(newest)
        x.jobs=dirs2.map(d=>({name:d.name,path:d.path,modified:d.modified}))
        x.focus=x.bound===x.project&&x.jobs.find(j=>j.name===x.active)||null
    }
    async function files(x){
        x.fileIssue=false
        if(x.recent){
            const r=await get(x,"/api/session/"+server.EncodeUri(x.s.id)+"/diff")
            if(!Array.isArray(r?.data))x.fileIssue=true
            x.files=[]
            for(const change of collection(r?.data)){
                const path=ws.Relative(change.file||change.path||"",x.s.directory)?.replace(/\\/g,"/")
                if(!pathOK(path)||x.root&&!path.startsWith(x.root+"/")||path.split("/").some(internal))continue
                x.files.push({name:basename(path),path,delta:"+"+(change.additions??"—")+"  −"+(change.deletions??"—"),deleted:change.status==="deleted"})
            }
        }else x.files=x.folder?(await list(x,x.folder,true)).sort((a,b)=>Number(b.isDir)-Number(a.isDir)||newest(a,b)):rootPaths.map(name=>({name,path:name,isDir:true}))
    }
    async function gallery(x){
        const dirs=x.jobs.flatMap(j=>["previews","exports","versions"].map(k=>({dir:j.path+"/"+k,job:j.name,depth:0})))
        dirs.unshift({dir:x.root?x.root+"/delivery":"previews",job:"",depth:0})
        if(x.root)dirs.push({dir:x.root+"/previews",job:"",depth:0})
        x.shots=[];x.cut=false
        let count=0
        while(dirs.length&&count<240&&x.shots.length<1000){
            const group=dirs.splice(0,6)
            count+=group.length
            for(const {d,entries} of await batches(group,async d=>({d,entries:await list(x,d.dir)}))){
                for(const f of entries){
                    if(f.isDir&&!/^(?:maps?|textures?|assets?|cache)$/i.test(f.name)){
                        if(d.depth<3)dirs.push({...d,dir:f.path,depth:d.depth+1});else x.cut=true
                    }else if(!f.isDir&&photo(f.name))x.shots.push({...f,job:d.job})
                }
            }
        }
        x.cut=x.cut||!!dirs.length
        x.shots.sort(newest)
        if(!x.shots.some(a=>a.job===x.album))x.album=""
        if(!x.shots.some(a=>a.path===x.selected))x.selected=""
        if(!x.shots.some(a=>a.path===x.compare)){x.compare="";x.pair=false}
    }
    async function passport(x){
        x.cards=(await batches(x.jobs,async j=>{
            const card=await json(x,j.path+"/passport.json")
            if(!card||card.profile!==x.mode||card.job!==j.name||x.root&&card.project!==x.project)return null
            let receipt=null
            if(card.phase==="accepted"){
                const r=await json(x,j.path+"/accepted/receipt.json")
                if(r?.job===card.job&&r.profile===x.mode&&r.project===card.project)receipt=r
            }
            return {...j,card,receipt,modified:when(collection(card.history).slice(-1)[0]?.at)||j.modified}
        })).filter(Boolean).sort(newest)
        const entries=(await list(x,"checkpoints")).filter(f=>!f.isDir&&f.name.endsWith(".json")&&cpId(f.name.slice(0,-5))).sort(newest)
        x.points=(await batches(entries.slice(0,100),async f=>{
            const p=await json(x,f.path)
            if(p?.id+".json"===f.name&&p.profile===x.mode&&(x.root?p.project===x.project:!p.project))return p
        })).filter(Boolean)
        x.pointLimit=entries.length>100
        x.activity=[]
        if(x.bound===x.project){
            const r=await get(x,"/api/session/"+server.EncodeUri(x.s.id)+"/message?limit=40&order=desc")
            for(const m of collection(r?.data))for(const t of collection(m.content)){
                if(t.type!=="tool"||t.state?.status!=="completed"||!/^((mnemos_(context|recall|capture|handoff))|workspace_(takeover|adapt|offer|accept|site_build))$/.test(t.name))continue
                const args=t.state.input||{}
                if(args.project&&args.project!==x.project)continue
                const raw=collection(t.state.content).find(c=>c.type==="text")?.text
                let data
                try{data=JSON.parse(raw)}catch{}
                if(data?.project&&data.project!==x.project||data?.ok===false||data?.error)continue
                const memo=t.name==="mnemos_context"?data:data?.mnemos
                const match=memo?.scope===(x.root?"project-"+x.project.toLowerCase():"contour")
                x.activity.push({name:t.name,at:t.time?.completed||m.time?.created,id:m.id,brief:match?preview(memo.memory||memo.briefing,520):""})
            }
        }
    }
    async function agents(x){
        const map=new Map(),s=x.s
        for(const a of sessions.List())if(a.parentId&&tidy(a.directory)===tidy(s.directory))map.set(a.id,a)
        let queue=[s.id],budget=32
        const seen=new Set()
        x.cut=false;x.unavailable=false
        while(queue.length&&budget>0){
            const group=queue.splice(0,Math.min(5,budget)).filter(k=>!seen.has(k))
            budget-=group.length
            for(const parent of group)seen.add(parent)
            await Promise.all(group.map(async parent=>{
                const r=await get(x,"/api/session?limit=100&parentID="+server.EncodeUri(parent))
                if(!Array.isArray(r?.data)){x.unavailable=true;return}
                if(r.data.length===100)x.cut=true
                for(const a of r.data){
                    if(a.parentID!==parent||tidy(a.location?.directory)!==tidy(s.directory)||a.time?.archived||!a.id)continue
                    const t=a.time||{}
                    map.set(a.id,{...map.get(a.id),id:a.id,title:a.title,directory:s.directory,serverId:s.serverId,parentId:parent,
                        agent:a.agent,cost:a.cost,busy:(t.busy||0)>(t.idle||0),created:t.created,updated:t.updated,
                        idle:t.idle,outcome:a.outcome,modelId:a.model?.id})
                    if(!seen.has(a.id))queue.push(a.id)
                }
            }))
        }
        x.cut=x.cut||!!queue.length
        x.agents=descendants(s,[...map.values()])
        x.clock=Date.now()
    }
    const loaders={files,gallery,passport,agents}
    function load(x,page,again=false){
        if(!valid(x)||!loaders[page])return
        x.busy=true;x.error=false;x.page=page
        const serial=++x.version
        const tmp={...x}
        spawn(async()=>{
            try{
                if(page!=="agents"&&(!tmp.projects||again))await index(tmp)
                await loaders[page](tmp)
                if(valid(x)&&x.version===serial)Object.assign(x,tmp,{loaded:page})
            }catch{if(valid(x)&&x.version===serial)x.error=true}
            finally{if(valid(x)&&x.version===serial){x.busy=false;changed.Fire()}}
        })
    }
    function render(view,s,page,rows,width=500){
        if(!loaders[page])return
        if(!current||current.s.id!==s.id||!same(current.s))current=blank(s)
        const x=current
        if(x.page!==page)load(x,page,true)
        const act=fn=>view.Handler(()=>{if(valid(x)){fn();changed.Fire()}})
        const btn=(k,n,f)=>button(k,n,act(f))
        const item=(k,n,f,parts)=>panelRow(k,n,act(f),parts)
        const switchTo=(name,dir)=>{
            if(dir!==undefined){x.folder=dir;x.offset=0;x.recent=false}
            go(name);load(x,name)
        }
        const openFile=p=>{if(pathOK(p))ws.OpenFile(s.id,p)}
        const reveal=p=>{
            if(!pathOK(p))return
            const dir=s.directory.replace(/[\\/]+$/,"")
            system.Reveal(dir+"/"+p)
        }
        const folder=p=>switchTo("files",p)
        const draft=value=>{
            const input=service("Composer")
            if(sessions.Routed()?.busy||input.Text()?.trim()||tidy(input.Directory())!==tidy(s.directory)){
                toast.Info("Дождитесь ответа и освободите поле ввода в этом чате.");return
            }
            input.SetText(value);input.Focus()
        }
        if(x.error){rows.push(section([heading("Не удалось прочитать данные"),text("Проверьте папку контура и нажмите «Обновить».")]));return}
        if(x.busy&&(x.loaded!==page||page!=="agents")){rows.push(text("Читаю данные…"));return}
        if(page==="agents"){
            const list=x.agents,working=list.filter(a=>a.busy).length
            const costs=list.filter(a=>Number.isFinite(a.cost))
            const money=n=>Number.isFinite(n)?"$"+n.toFixed(4):"—"
            rows.push(section([line("Основной агент",s.agent||"OpenCode",blue),heading(preview(s.title,100)||"Текущий чат"),
                line("Субагенты",working+" в работе  /  "+list.length,mint),
                line("Сумма по дочерним чатам",costs.length?money(costs.reduce((n,a)=>n+a.cost,0)):"—"),
                tiny("Обновлено "+date(x.clock)+(x.unavailable?" · Только локальные данные":x.cut?" · Неполное дерево":""))]))
            if(!list.length)rows.push(section([heading("Нет дочерних чатов"),text("Здесь появятся задачи, которые агент делегирует из этой сессии.")]))
            for(const [i,a] of list.entries()){
                const end=a.busy?Date.now():a.idle||a.updated
                const status=({"waiting-permission":"Доступ","waiting-question":"Вопрос",error:"Ошибка"})[a.status]||
                    (a.busy?"Работает":({succeeded:"Готово",failed:"Ошибка",cancelled:"Остановлен"})[a.outcome]||"Нет активности")
                const parent=list.find(y=>y.id===a.parentId)
                const parts=[line("└ ".repeat(Math.min(a.level,4))+(a.agent||"Агент"),status,a.busy?blue:status==="Готово"?mint:amber),
                    text(preview(a.title,145)||"Без названия","text-chrome")]
                if(parent)parts.push(tiny("От "+preview(parent.title||parent.agent,72)))
                parts.push(line(a.modelId||"Модель не указана",(end&&a.created?elapsed((end-a.created)/1000):"—")+"   ·   "+money(a.cost)))
                rows.push(section([item("agent-"+i,"Открыть дочерний чат",()=>service("Tabs").Open({sessionId:a.id,server:s.serverId,focus:true}),parts)]))
            }
            return
        }
        rows.push(item("object-picker","Выбрать объект",()=>x.picking=!x.picking,[
            line(x.project===x.bound&&x.root?"Объект чата":x.root?"Просмотр объекта":"Весь контур",x.picking?"Скрыть  ▴":"Выбрать  ▾",blue),
            ...(x.root?[heading(preview(x.object?.title||x.project,100))]:[])
        ]))
        if(x.picking){
            for(const [i,k] of ["",...x.projects].entries()){
                const name=k||"Весь контур"
                rows.push(item("select-"+i,name,()=>{current=blank(s);current.project=k;current.force=true;load(current,page,true)},[text(name,k===x.project?mint:"text-chrome")]))
            }
            if(!x.projects.length)rows.push(text("В этом контуре пока нет объектов."))
            return
        }
        if(!x.root&&x.projects.length&&page!=="files")rows.push(text("Выберите объект выше. Здесь показаны только задания вне папок объектов.",amber))
        if(page==="files"){
            rows.push(row([btn("files-tree","Папки",()=>{x.offset=0;x.recent=false;load(x,page)}),
                btn("files-diff","Изменения чата",()=>{x.offset=0;x.recent=true;load(x,page)})]))
            if(!x.recent){
                if(x.folder)rows.push(text(x.folder,"text-chrome"))
                const controls=[]
                if(x.folder)controls.push(btn("files-up","↑  Выше",()=>{
                    const parent=x.folder.split("/").slice(0,-1).join("/")
                    if(x.folder===x.root){x.picking=true;return}
                    folder(parent)
                }))
                if(x.focus&&x.folder!==x.focus.path)controls.push(btn("files-job","Задание",()=>folder(x.focus.path)))
                if(x.folder)controls.push(btn("files-os","Проводник",()=>{if(!system.OpenPath(s.directory+"/"+x.folder))reveal(x.folder)}))
                if(controls.length)rows.push(row(controls))
            }
            if(!x.files.length)rows.push(text(x.fileIssue?"Список изменений недоступен.":x.recent?"OpenCode не сообщил об изменениях в выбранной области. Файлы из DCC могут не попадать в diff.":"В этой папке пока нет файлов."))
            for(const [idx,f] of x.files.slice(x.offset,x.offset+36).entries()){
                const label=f.isDir?(Object.prototype.hasOwnProperty.call(labels,f.name)?labels[f.name]+"  /  "+f.name:f.name):f.name
                const parts=[text((f.isDir?"▸   ":"")+label,f.isDir?blue:"text-chrome")]
                if(x.recent)parts.push(tiny(f.path))
                if(!f.isDir)parts.push(tiny(f.delta||bytes(f.size)+"  ·  "+date(f.modified)))
                rows.push(item("fs-"+idx,label,()=>{
                    if(f.deleted){toast.Info("Файл удалён");return}
                    if(f.isDir){
                        if(x.folder==="projects"&&x.projects.includes(f.name)){current=blank(s);current.project=f.name;load(current,page,true);return}
                        folder(f.path)
                    }else if(dataFile(f.path)||photo(f.name))openFile(f.path)
                    else reveal(f.path)
                },parts))
            }
            if(x.files.length>36)rows.push(row([btn("fs-prev","Назад",()=>x.offset=Math.max(0,x.offset-36)),tiny((x.offset+1)+"–"+Math.min(x.offset+36,x.files.length)+" из "+x.files.length),
                btn("fs-next","Далее",()=>{if(x.offset+36<x.files.length)x.offset+=36})]))
            return
        }
        if(page==="gallery"){
            const shots=x.shots.filter(a=>!x.album||a.job===x.album)
            const first=x.shots.find(a=>a.path===x.selected),second=x.shots.find(a=>a.path===x.compare)
            function frame(f,h){
                try{
                    const id=images.LoadWorkspace(f.path,{maxSize:h>160?1080:400})
                    if(id&&images.State(id)?.status!=="failed")return ui.image({image:id,w:"full",h,radius:7,fit:"contain",placeholder:"surface-2",label:f.name})
                }catch{}
                return tiny("Нет миниатюры · "+f.name)
            }
            const card=(f,k)=>section([line(k,date(f.modified),blue),frame(f,second?width>=430?165:112:x.pair?108:228),text(f.name,"text-chrome"),tiny(f.job||"Выдача проекта"),
                row([btn(k+"-open","Открыть",()=>openFile(f.path)),btn(k+"-dir","В папке",()=>reveal(f.path))])])
            if(first){
                rows.push(row([btn("shots-back","К галерее",()=>{x.selected="";x.compare="";x.pair=false;x.album=""}),
                    btn("shots-pair",second?"Убрать B":x.pair?"Отмена":"Сравнить",()=>{x.compare="";x.pair=!x.pair})]))
                if(second&&width>=430){
                    rows.push(row([first,second].map((f,i)=>ui.col({grow:1,minW:0,w:0},[card(f,i?"B":"A")]))))
                }else{
                    rows.push(card(first,"A"))
                    if(second)rows.push(card(second,"B"))
                }
                if(!x.pair){
                    const idx=shots.indexOf(first)
                    if(second)rows.push(btn("shots-flip","Поменять A и B",()=>{const a=x.selected;x.selected=x.compare;x.compare=a}))
                    else if(shots.length>1)rows.push(row([btn("shots-prev","←",()=>x.selected=shots[(idx+shots.length-1)%shots.length].path),tiny((idx+1)+" из "+shots.length),btn("shots-next","→",()=>x.selected=shots[(idx+1)%shots.length].path)]))
                    if(!second&&x.focus?.name===first.job&&x.project===x.bound){
                        const actions=[btn("shot-fix","На доработку",()=>draft("Доработай результат "+first.path+". Изменения, которые нужны: "))]
                        if(x.phase==="verified")actions.unshift(btn("shot-ok","Принять",()=>draft("/accept")))
                        rows.push(row(actions),tiny("Готовит черновик. /accept относится ко всему проверенному заданию."))
                    }
                    return
                }
                rows.push(heading("Выберите кадр B"))
            }
            const albums=[...new Set(x.shots.map(f=>f.job).filter(Boolean))]
            rows.push(line(shots.length+" изображений",x.cut?"Часть папок":"Новые сверху",x.cut?amber:"text-weak"))
            if(albums.length)rows.push(btn("shots-filter",x.menu?"Свернуть список":x.album?preview(x.album,26)+"  ▾":"Все задания  ▾",()=>x.menu=!x.menu))
            if(x.menu){
                for(const [i,name] of ["",...albums].entries())rows.push(item("album-"+i,name||"Все задания",()=>{x.album=name;x.limit=16;x.menu=false},[text(name||"Все задания",x.album===name?mint:"text-chrome")]))
                return
            }
            if(!shots.length)rows.push(section([heading("Пока нет превью"),text("Сюда попадут PNG, JPEG, GIF и WebP из previews, exports, versions и папки выдачи.")]))
            const candidates=shots.filter(f=>!x.pair||f.path!==x.selected)
            if(x.pair&&!candidates.length)rows.push(tiny("Для сравнения нужен второй кадр. Выберите другое задание."))
            for(let i=0;i<Math.min(x.limit,candidates.length);i+=2){
                const cells=candidates.slice(i,i+2).map((f,k)=>ui.col({key:"shot-"+(i+k),w:0,minW:0,grow:1,pad:5,gap:4,role:"button",label:f.name,radius:7,fill:"surface-1",hover:"surface-hover",
                    onPress:act(()=>{if(x.pair){x.compare=f.path;x.pair=false;x.album=""}else{x.selected=f.path;x.compare=""}})},[
                    frame(f,108),text(preview(f.name,32),"text-chrome",11),tiny(date(f.modified))]))
                if(cells.length===1)cells.push(ui.spacer({grow:1}))
                rows.push(row(cells))
            }
            if(candidates.length>x.limit)rows.push(btn("shots-more","Ещё изображения",()=>x.limit+=16))
            return
        }
        const accepted=x.cards.filter(j=>j.card.phase==="accepted")
        const byPhase=p=>x.cards.filter(j=>j.card.phase===p).length
        const focus=x.cards.find(j=>j.name===x.focus?.name)
        const openJob=j=>folder(j.path)
        const expand=k=>{x.expanded=x.expanded===k?"":k}
        rows.push(row([sub(view,"object-card","Паспорт",!x.memory,()=>{x.memory=false;x.expanded="";changed.Fire()}),
            sub(view,"object-memory","Память",x.memory,()=>{x.memory=true;x.expanded="";changed.Fire()})]))
        if(!x.memory){
            rows.push(section([line("Задания",String(x.jobs.length),blue),line("В работе",String(byPhase("production"))),
                line("Проверено",String(byPhase("verified")),amber),line("Принято",String(accepted.length),mint),
                row([btn("object-files","Файлы",()=>folder(x.root)),btn("object-shots","Результаты",()=>switchTo("gallery"))])]))
            if(focus)rows.push(section([line("В чате",stage[focus.card.phase]||"—",blue),heading(focus.name),text(preview(focus.card.task,280)),
                row([btn("object-in","Исходники",()=>folder(focus.path+"/inbox")),btn("object-scene","Сцены",()=>folder(focus.path+"/scene"))])]))
            if(x.points.length){
                const p=x.points[0]
                rows.push(section([line("Последняя точка",date(p.time),mint),text(preview(p.goal,145),"text-chrome"),tiny("Далее · "+preview(p.next_step,145)),
                    row([btn("cp-show","Открыть",()=>openFile("checkpoints/"+p.id+".json")),btn("cp-go","/takeover",()=>service("Layout").OpenDraft({directory:s.directory,prompt:"/takeover "+p.id}))])]))
            }else rows.push(tiny(x.pointLimit?"Среди последних 100 точек совпадений нет.":"Для выбранной области чекпоинтов пока нет."))
            if(!x.jobs.length)rows.push(text("Здесь появятся задания после начала работы над объектом."))
            for(const [i,j] of x.cards.entries()){
                const parts=[line(stage[j.card.phase]||"Паспорт",date(j.modified),j.card.phase==="accepted"?mint:blue),text(j.name,"text-chrome")]
                rows.push(item("job-"+i,j.name,()=>expand(j.name),parts))
                if(x.expanded===j.name)rows.push(section([text(preview(j.card.task,400)),tiny("Сценарий · "+preview(j.card.scenario,70)),
                    row([btn("job-doc","Паспорт",()=>openFile(j.path+"/passport.json")),btn("job-dir","Папка",()=>openJob(j)),btn("job-src","Скрипты",()=>folder(j.path+"/scripts"))])]))
            }
            if(x.jobs.length!==x.cards.length)rows.push(tiny("Без читаемого паспорта · "+(x.jobs.length-x.cards.length)))
        }else{
            const marked=accepted.filter(j=>j.receipt?.mnemos==="saved")
            const count=k=>accepted.reduce((n,j)=>n+collection(j.card.retrospective?.[k]).length,0)
            rows.push(section([line("Mnemos · записи при приёмке",marked.length+" из "+accepted.length,marked.length?mint:"text-weak"),
                line("Успешные решения",String(count("worked")),mint),line("Неудачные подходы",String(count("failed")),amber),
                line("Приёмы для повторения",String(count("reusable")),blue),
                tiny("По паспортам и квитанциям объекта. Числа не отражают всю базу Mnemos.")]))
            const reuse=focus?.card?.reuse
            const runs=collection(focus?.card?.tool_runs)
            if(reuse||runs.length){
                const details=[heading("В текущем задании")]
                for(const a of collection(reuse?.cases).slice(0,8))details.push(tiny("Подобран опыт · "+preview(a.job,80),blue))
                for(const a of collection(reuse?.tools).slice(0,8))details.push(tiny("Предложен инструмент · "+preview(a.id||a.name||a,80)))
                for(const r of runs.slice(-8))details.push(tiny((r.ok?"Запущен · ":"Сбой · ")+preview(r.id,80),r.ok?mint:amber))
                if(details.length>1)rows.push(section(details))
            }
            if(x.activity.length){
                rows.push(heading("Вызовы в последних 40 сообщениях"))
                for(const [i,a] of x.activity.slice(0,8).entries())rows.push(item("memo-"+i,a.name,()=>service("Timeline").ScrollToMessage(s.id,a.id,{highlight:true}),[line(a.name,date(a.at),blue),...(a.brief?[tiny(a.brief)]:[])]))
            }
            if(x.points.length){
                const points=x.points.filter(p=>p.decisions?.length||p.blockers?.length)
                for(const [i,p] of points.slice(0,4).entries())rows.push(item("decision-"+i,"Решения",()=>openFile("checkpoints/"+p.id+".json"),
                    [line("Решения · "+(p.job||"объект"),date(p.time),blue),text(preview(p.decisions||p.blockers,150))]))
            }
            rows.push(heading("Опыт принятых заданий"))
            if(!accepted.length)rows.push(text("Разборы появятся после /accept."))
            for(const [i,j] of accepted.entries()){
                const state=({saved:"Сохранено",unavailable:"Нет связи",check:"Нужна проверка",pending:"Ожидает"})[j.receipt?.mnemos]||"Нет квитанции"
                rows.push(item("case-"+i,j.name,()=>expand(j.name),[line("Mnemos · "+state,date(j.modified),state==="Сохранено"?mint:amber),text(j.name,"text-chrome")]))
                if(x.expanded===j.name){
                    const body=[]
                    for(const [k,title,c] of [["worked","Сработало",mint],["failed","Не сработало",amber],["reusable","Применить снова",blue],["specific","Только для объекта","text-weak"]]){
                        const entries=collection(j.card.retrospective?.[k])
                        if(entries.length)body.push(text(title,c),...entries.slice(0,8).map(v=>text("• "+preview(v,340))))
                    }
                    body.push(row([btn("retro","Разбор",()=>openFile(j.path+"/accepted/RETRO.md")),btn("scripts","Скрипты",()=>folder(j.path+"/scripts"))]))
                    rows.push(section(body))
                }
            }
        }
    }
    return {render,refresh:page=>{if(current&&loaders[page])load(current,page,true)},
        tick:page=>{if(page==="agents"&&current&&!current.busy&&Date.now()-current.clock>=6000)load(current,page)}}
}
module.exports={controller,descendants,pathOK}


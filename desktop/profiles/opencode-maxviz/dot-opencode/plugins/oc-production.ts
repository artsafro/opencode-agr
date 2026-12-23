import { Plugin } from "@opencode/plugin"
import { Tool } from "@opencode/plugin/effect"
import path from "node:path"
import fs from "node:fs"
import { createHash } from "node:crypto"

const primaryRead=new Set(["maxdev_list_max_instances", "maxdev_select_max_instance", "maxdev_get_selected_max_instance", "maxdev_release_max_instance", "maxdev_query_scene", "maxdev_get_bridge_status", "maxdev_get_instances", "maxdev_get_dependencies", "maxdev_resolve_node_refs", "maxdev_get_hierarchy", "maxdev_get_object_properties", "maxdev_analyze_node_orientation", "maxdev_inspect_mesh", "maxdev_geometry_qa", "maxdev_contact_check", "maxdev_inspect_curve", "maxdev_get_materials", "maxdev_get_material_slots", "maxdev_inspect_material_network", "maxdev_material_roles", "maxdev_inspect_object", "maxdev_inspect_properties", "maxdev_inspect_modifier_properties", "maxdev_inspect_plugin_class", "maxdev_inspect_plugin_instance", "maxdev_get_plugin_manifest", "maxdev_lighting_capabilities", "maxdev_inspect_lights", "maxdev_get_railclone_output", "maxdev_get_camera_sequence"])
const primaryChange=n=>n.startsWith('maxdev_')&&!primaryRead.has(n)
const production=/^(write|edit|apply_patch|multiedit|bash|shell|patch|blender_(execute|render)|maxviz_max_(run_|scene_(save|merge)|import_|export_|transform_|material_(create|assign)|render_(start|settings_set)|tool_api_call)|revit_revit_(export_|save_|create_|move_|set_|place_)|rizomuv_(load|save|unfold|optimize|pack)|agrtools_.*(apply|write|export))/
const deny=message=>{throw new Tool.Error({message})}
const normalize=n=>n.replace(/^mcp[.:/]/,"").replace(/[.:/]/g,"_")
function changesCAD(n,v){
    if(!n.startsWith("autocad_"))return false
    try{
        const ops=typeof v.operations==="string"?JSON.parse(v.operations):v.operations
        return !Array.isArray(ops) || ops.some(op=>!(/^(check_running|connect|info|list|get|inspect|query|count|status|search|read)(_|$)/.test(op.action)))
    }catch{return true}
}
const safePath=(file,root,base)=>{
    if(typeof file!=="string" || !file || file.includes("\0"))return false
    const full=path.resolve(base,file)
    const rel=path.relative(root,full)
    if(!rel || path.isAbsolute(rel) || rel.startsWith("..") || rel.includes(":"))return false
    if(!/^(scripts|work|scene|versions|previews|reports|exports)[\\/]/i.test(rel))return false
    let p=full
    while(p!==root){
        if(fs.existsSync(p)){
            const info=fs.lstatSync(p)
            if(info.isSymbolicLink() || (info.isFile() && info.nlink!==1))return false
        }
        if(p===path.dirname(p))return false
        p=path.dirname(p)
    }
    return true
}
// Send no script, prompt, filename or bridge payload to the operations journal.
const readJson=file=>{try{if(fs.statSync(file).size<131072)return JSON.parse(fs.readFileSync(file,"utf8"))}catch{}return null}
const body=result=>{
    const c=result?.content
    const text=typeof c==="string"?c:Array.isArray(c)?c.find(x=>x.type==="text")?.text:null
    try{return JSON.parse(text)}catch{return result?.output||{}}
}
function safeDir(where){
    const s=fs.lstatSync(where)
    if(!s.isDirectory()||s.isSymbolicLink()||fs.realpathSync(where).toLowerCase()!==path.resolve(where).toLowerCase())throw Error("Unsafe directory")
    return where
}
function save(file,data){
    safeDir(path.dirname(file))
    const t=file+"."+process.pid+"."+Math.random().toString(36).slice(2)+".tmp"
    fs.writeFileSync(t,data,{flag:"wx"})
    fs.renameSync(t,file)
}
function progress(dir,start,phase){
    const elapsed=Math.max(0,Math.floor((Date.now()-start)/1000))
    let text="",latest=start-1
    for(const f of fs.readdirSync(dir).filter(x=>/\.(log|txt)$/i.test(x)).slice(-120)){
        const file=path.join(dir,f),s=fs.lstatSync(file)
        if(!s.isFile()||s.nlink!==1||s.mtimeMs<=latest||s.mtimeMs<start)continue
        const b=Buffer.alloc(Math.min(8192,s.size))
        const fd=fs.openSync(file,'r')
        try{fs.readSync(fd,b,0,b.length,s.size-b.length)}finally{fs.closeSync(fd)}
        const lines=b.toString().split(/\r?\n/).filter(x=>/^(?:OC_PROGRESS|attached|assigned|processed|progress|обработано)\s*[:=]?\s*\d+\s*\/\s*\d+/i.test(x))
        if(lines.length){text=lines.at(-1);latest=s.mtimeMs}
    }
    const m=text.match(/(\d+)\s*\/\s*(\d+)/)
    const r={phase,elapsed_s:elapsed,updated:new Date().toISOString()}
    if(m&&+m[2]>0&&+m[1]<=+m[2]){
        r.done=+m[1];r.total=+m[2];r.percent=Math.floor(100*r.done/r.total)
        r.counter_age_s=Math.max(0,Math.floor((Date.now()-latest)/1000))
        if(phase==="running"&&r.counter_age_s<20&&r.done>0&&r.done<r.total&&elapsed>2)
            r.eta_s=Math.ceil(elapsed*(r.total-r.done)/r.done)
    }
    return r
}
function update(rec,phase){
    if(!rec.dir)return
    try{
        const r=progress(rec.dir,rec.start,phase)
        r.tool=rec.tool
        save(path.join(rec.dir,"oc-progress.json"),JSON.stringify(r))
        const label={running:"Выполняется",returned:"Получен ответ · проверить результат",uncertain:"Ответ не подтверждён · проверить сцену",error:"Операция требует проверки"}[phase]
        const meter=r.total?'<progress max="100" value="'+r.percent+'"></progress><p>'+r.done+' / '+r.total+' · '+r.percent+'% · счётчик '+r.counter_age_s+' с назад</p>':'<progress></progress><p>Ожидание данных о количестве</p>'
        save(path.join(rec.dir,"oc-progress.html"),'<!doctype html><html lang="ru"><meta charset="utf-8"><meta http-equiv="refresh" content="5"><title>OpenCode · Ход работы</title><style>body{background:#12171c;color:#edf2f5;font:18px system-ui;max-width:620px;margin:12vh auto;padding:24px}progress{width:100%;accent-color:#74dfc4}small{color:#c1ced9}</style><main><small>OpenCode · '+rec.tool+'</small><h2>'+label+'</h2>'+meter+'<p>Прошло '+r.elapsed_s+' с'+(r.eta_s?' · ориентир до конца этапа '+r.eta_s+' с':'')+'</p><small>Обновлено '+new Date().toLocaleString('ru-RU')+'. Если время не меняется, проверьте журнал.</small></main>')
    }catch{}
}
function note(s,n,kind,version){
    if(!s||s.phase==="accepted"||!/^[a-z0-9_]{1,94}$/i.test(n))return
    try{
        const dir=safeDir(path.join(s.root,"work")),file=path.join(dir,"oc-events.json")
        const a=readJson(file),items=Array.isArray(a)?a.slice(-59):[]
        items.push({time:new Date().toISOString(),tool:n,kind,version:/^20\d\d$/.test(String(version))?String(version):null})
        save(file,JSON.stringify(items))
    }catch{}
}
// Keep offsets and newlines. Quoted identifiers are legal even for keywords.
// The marker for string literals cannot be mistaken for a MAXScript identifier.
function mxTokens(src){
    return src.replace(/@"(?:""|[^"])*"|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|--[^\n]*|\/\*[\s\S]*?\*\//g,x=>{
        const blank=x.replace(/[^\r\n]/g," ")
        return /^@?"/.test(x)?"§"+blank.slice(1):blank
    })
}
const mxTips={
    mxs_reserved:"fn и function — ключевые слова. Для имени файла используй fileName, переименуй переменную во всех обращениях.",
    mxs_eof:"readLine не возвращает undefined в конце FileStream. Проверь открытие, читай внутри while not (eof fh) do (local line = readLine fh) и закрой поток также при ошибке.",
    mxs_array:"Массив нельзя вызывать как функцию. Вместо (items names join:...) пройди for item in items do (…) и собери имена по item.name с явным разделителем.",
    mxs_bool:"Сравнение даёт Boolean. Для текста используй ((value != undefined) as string).",
    mxs_script:"Ошибка MAXScript. Сверь место сбоя и типы на минимальном примере. Исправь код до повторного вызова."
}
function maxDiagnostics(src){
    const text=mxTokens(src), hits=[]
    function add(kind,index){
        if(!hits.some(x=>x.kind===kind))hits.push({kind,line:text.slice(0,index).split("\n").length})
    }
    const reserved=/\b(?:for|local|global|fn|function)\s+(?:fn|function)\b/i.exec(text)
    if(reserved)add("mxs_reserved",reserved.index)
    // Match the unsafe sentinel loop, not every readLine (including .NET ReadLine()).
    const sentinel=/\b([a-z_]\w*)\s*=\s*\(?\s*readLine\s+([a-z_]\w*)\b[ \t)]*(?:;|\r?\n)\s*while\s*\(?\s*\1\s*!=\s*undefined\s*\)?\s*do\b/i.exec(text)
    if(sentinel)add("mxs_eof",sentinel.index)
    const arrayCall=/\(\s*([a-z_]\w*)\s+names?\s+join\s*:/i.exec(text)
    if(arrayCall&&new RegExp("\\b"+arrayCall[1]+"\\s*=\\s*#\\s*\\(","i").test(text))add("mxs_array",arrayCall.index)
    const bool=/§\s*\+\s*\(\s*[\w.]+[ \t]*(?:!=|==|>=|<=|>|<)[ \t]*(?:[\w.]+|§)\s*\)(?!\s*as\b)/i.exec(text)
    if(bool)add("mxs_bool",bool.index)
    return hits.sort((a,b)=>a.line-b.line)
}
function mxError(msg){
    if(/read past end of file/i.test(msg))return "mxs_eof"
    if(/at function, expected name/i.test(msg))return "mxs_reserved"
    if(/call needs function or class,\s*got:\s*(?:#\(|array)/i.test(msg))return "mxs_array"
    if(/unable to convert:\s*(true|false)\s+to type:\s*string/i.test(msg))return "mxs_bool"
    if(/MAXScriptError|MAXScript execution failed|-- (?:Syntax|Type|Runtime) error:/i.test(msg))return "mxs_script"
}
function jobScript(file,s,base){
    if(typeof file!=="string"||!path.isAbsolute(file)||!/\.(?:ms|mcr)$/i.test(file)||!safePath(file,s.root,base))return
    if(!fs.existsSync(file))return
    const st=fs.lstatSync(file)
    if(!st.isFile()||st.size>500000)return
    const buf=fs.readFileSync(file)
    return buf[0]===255&&buf[1]===254?buf.toString("utf16le"):buf.toString("utf8")
}
function mxInspect(code,s,base,fail){
    const sources=[String(code)]
    // Inspect literal fileIn targets from this job only. Never evaluate an expression.
    let complete=true
    for(const m of mxTokens(sources[0]).matchAll(/\bfileIn\b/gi)){
        const arg=/^\s*(?:\(\s*)?(?:@"([^"]+)"|"((?:\\.|[^"\\])*)")(?!\s*\+)/i.exec(sources[0].slice(m.index+m[0].length))
        const literal=arg?.[1]??arg?.[2]?.replace(/\\\\/g,"\\")
        const body=sources.length<9?jobScript(literal,s,base):undefined
        if(body===undefined){complete=false;continue}
        sources.push(body)
    }
    for(const [i,src] of sources.entries()){
        const errors=maxDiagnostics(src)
        if(errors.length)fail("MAXScript не отправлен в Max. "+(i?"fileIn №"+i+". ":"")+errors.map(x=>"Стр. "+x.line+" · "+mxTips[x.kind]).join(" "),errors[0].kind)
        const reason=lint(src)
        if(reason)fail(reason)
    }
    if(!complete)return
    return createHash("sha256").update(JSON.stringify(sources)).digest("hex")
}
function lint(src){
    if(!src)return ""
    const code=src.replace(/@"(?:""|[^"])*"|"(?:\\.|[^"\\])*"|--[^\n]*|\/\*[\s\S]*?\*\//g," ")
    if(/\bEditable_Poly\s*\(\s*\)/i.test(code))return "Editable_Poly не создаётся так. Используй поддерживаемый конструктор и convertToPoly на копии."
    if(/\bgetClassInstances\s+Material\b/i.test(code))return "Для списка материалов используй sceneMaterials."
    if(/\b(?:box|sphere|plane)\s*\(\s*\)\s+[a-z]+\s*:/i.test(code))return "Убери пустые скобки перед именованными параметрами."
    if(!src.includes("/*")&&!src.includes("'")){
        const stack=[]
        for(const ch of code){
            if("([{".includes(ch))stack.push(ch)
            else if(")]}".includes(ch)&&stack.pop()!=="([{"[")]}".indexOf(ch)])return "Несогласованные скобки MAXScript."
        }
        if(stack.length)return "Скобки MAXScript не закрыты."
    }
    return ""
}
function issue(msg){
    if(/BLOCKED_BY_DIALOG|MAX_DIALOG_ERROR/i.test(msg))return "dialog"
    if(/TIMEOUT|timed out|timeout|ECONNRESET|transport closed|connection lost|aborted/i.test(msg))return "uncertain"
    if(/USER_BUSY/i.test(msg))return "busy"
    if(/activity|VALIDATION_FAILED|BAD_PARAM|Invalid arguments/i.test(msg))return "arguments"
    if(/permission|denied|not allowed|safe mode/i.test(msg))return "permission"
    return "execution"
}
const hints={
    uncertain:"Истекло время ожидания или потеряна связь. Не повторяй запись и не переключай мост. Проверь журнал и сцену.",
    busy:"Пользователь занят. Не обходи USER_BUSY и не записывай до повторной проверки состояния.",
    dialog:"Проверь открытое окно Max. Не повторяй команду и не отвечай на диалог за пользователя.",
    arguments:"Сверь типы и пределы с текущей схемой инструмента.",
    permission:"Не обходи отказ в доступе другим инструментом.",
    execution:"Сверь последний успешный этап и журнал. Проверь одну гипотезу на копии."
}


export default Plugin.define({
    id:"oc-production",
    async setup(ctx){
        const base=ctx.location.directory
        const policy=fs.readFileSync(path.join(base,".opencode","pipeline.md"),"utf8")
        const diagnostics=new Map(), rejectedScripts=new Map()
        const bindings=new Map()
        const consent=new Map()
        const get=async sid=>{
            const s=bindings.get(sid) || await ctx.storage.get("job-"+sid)
            if(!s)return
            try{
                const card=JSON.parse(fs.readFileSync(path.join(s.root,"passport.json"),"utf8"))
                if(card.job.toLowerCase()!==s.job.toLowerCase() || card.project!==s.project)return
                return {...s,phase:card.phase,scenario:card.scenario}
            }catch{return}
        }
        async function remember(sid,value){
            bindings.set(sid,value)
            await ctx.storage.set("job-"+sid,value)
        }
        // Task progress. Each chat has one snapshot; no prompt or tool payload is stored.
        const meterDir=path.join(base,".opencode","progress")
        const meterFile=sid=>/^[A-Za-z0-9_-]{4,128}$/.test(sid)?path.join(meterDir,sid+".json"):null
        function meterLast(sid){
            const file=meterFile(sid)
            if(!file||!fs.existsSync(meterDir))return null
            safeDir(meterDir)
            const v=readJson(file)
            return v?.schema===1&&v.sid===sid?v:null
        }
        function meterSave(sid,v){
            const file=meterFile(sid)
            if(!file)return
            safeDir(path.join(base,".opencode"))
            if(!fs.existsSync(meterDir))fs.mkdirSync(meterDir,{recursive:true})
            safeDir(meterDir)
            save(file,JSON.stringify({...v,sid,schema:1,updated:Date.now()}))
        }
        function meterPath(s){
            if(!s?.root)return ""
            const rel=path.relative(base,s.root).replace(/\\/g,"/")
            if(!/^(projects\/[^/]+\/)?jobs\/[^/]+$/.test(rel)||rel.includes(".."))return ""
            return rel+"/work/oc-progress.json"
        }
        const cleanTitle=v=>String(v||"").replace(/[\u0000-\u001f]+/g," ").replace(/\s+/g," ").trim().slice(0,74)
        function stageInput(sid,s,inp){
            const job=s?.job||""
            const now=Date.now()
            const old=meterLast(sid)
            if(!s||s.phase!=="production"||inp.job!==job)return {updated:false,reason:"Нужен активный паспорт текущего задания."}
            const done=inp.completed,total=inp.total,stage=cleanTitle(inp.stage)
            if(!Number.isInteger(done)||!Number.isInteger(total)||done<0||total<1||done>=total||total>100||!stage)return {updated:false,reason:"Проверь счётчики и короткое название этапа."}
            if(/https?:|[a-z]:[\\/]|[\\/]|password|api[_-]?key|bearer\s|пароль/i.test(stage))return {updated:false,reason:"В названии этапа не нужны пути и данные доступа."}
            const prior=old?.op===meterPath(s)&&old?.job===job&&old?.phase==="production"?old:null
            const first=prior?.started||now
            const eta=Number(inp.remaining_minutes)
            const observed=prior&&done>0&&now>first+15000&&now-first<7200000&&total===prior.total&&done>prior.done
            const seconds=Number.isFinite(eta)&&eta>0&&eta<=1440?Math.round(60*eta):observed?Math.ceil((now-first)/1000/done*(total-done)):0
            const deadline=seconds&&done<total?now+seconds*1000:0
            const value={job,phase:"production",stage,done,total,started:first,deadline,op:meterPath(s)}
            meterSave(sid,value)
            return {updated:true,completed:done,total}
        }
        if(ctx.tool.transform)await ctx.tool.transform(editor=>{
            if(!editor.add)return
            editor.add({
                name:"task_progress",options:{codemode:false},
                description:"Update the visible task progress bar for the bound job. At stage boundaries send the number of completed stages, total including final verification, current short Russian label and, if estimable, remaining minutes for the WHOLE task. Not a checkpoint. Do not call on every action.",
                input:{type:"object",properties:{
                    job:{type:"string"},completed:{type:"integer",minimum:0,maximum:100},total:{type:"integer",minimum:1,maximum:100},
                    stage:{type:"string",minLength:1,maxLength:74},remaining_minutes:{type:"number",minimum:0,maximum:1440}
                },required:["job","completed","total","stage"],additionalProperties:false},
                execute:async(input,c)=>{
                    try{return {content:JSON.stringify(stageInput(c.sessionID,await get(c.sessionID),input))}}
                    catch{return {content:JSON.stringify({updated:false,reason:"Индикатор сейчас недоступен. Продолжай работу."})}}
                }
            })
        })
        async function meterSync(sid,s,n,input){
            if(!s)return
            const card=readJson(path.join(s.root,"passport.json"))
            if(!card||card.job!==s.job||card.project!==s.project)return
            const old=meterLast(sid),prior=old?.op===meterPath(s)&&old?.job===s.job?old:null
            const finished=["verified","accepted"].includes(card.phase)
            const count=prior?.total||(Array.isArray(input?.plan)?input.plan.length:0)||card.plan?.length||0
            const stage=card.phase==="accepted"?"Принято":finished?"Проверено · ждёт приёмки":n==="workspace_verify"?"Доработка":prior?.stage||"Подготовка"
            const value={job:s.job,phase:card.phase,stage,total:count,done:finished?count:(prior?.done||0),
                started:prior?.started||Date.now(),op:meterPath(s),deadline:finished?0:(prior?.deadline||0)}
            meterSave(sid,value)
            // Index only confirmed project bindings, never prompt text or paths.
            if(meterFile(sid)&&meterPath(s).startsWith("projects/")&&s.project){
                const file=path.join(base,".opencode","project-chats.json")
                const index=readJson(file)||{schema:1,contour:path.basename(base),links:{}}
                if(index.schema===1&&index.contour===path.basename(base)&&index.links[sid]!==s.project){
                    index.links[sid]=s.project
                    save(file,JSON.stringify(index))
                }
            }
        }
        function meterOperation(sid,s,start,tool){
            try{
                const old=meterLast(sid)
                const v=old?.op===meterPath(s)&&old?.job===s.job&&old.phase==="production"?old:{stage:"Работа с моделью",job:s.job,phase:"production",done:0,total:0,started:start}
                meterSave(sid,{...v,op:meterPath(s),operationStart:start,operation:tool})
            }catch{}
        }
        function meterStop(sid,start){
            try{
                const v=meterLast(sid)
                if(v&&v.operationStart===start)meterSave(sid,{...v,operationStart:0,operation:""})
            }catch{}
        }
        const selected=new Map(), checks=new Map(), pending=new Map(), reserve=new Map()
        let current=0
        const runDir=path.join(process.env.LOCALAPPDATA||base,"OpenCode-Mnemos","operations")
        fs.mkdirSync(runDir,{recursive:true})
        safeDir(runDir)
        const tokens=id=>String(id).replace(/[^a-z0-9_-]/ig,"").slice(-90)
        const maxRead=n=>primaryRead.has(n)||/^maxviz_max_(list_instances|select_instance|health|scene_summary|query_scene|job_status|job_result|render_status|render_get_result)$/.test(n)
        const maxTool=n=>/^(maxdev_|maxviz_max_)/.test(n)
        const writeTool=(n,v)=>primaryChange(n)||production.test(n)||changesCAD(n,v)
        const appFor=n=>maxTool(n)?"max":n.split("_")[0]
        const pidOf=v=>Number(/pid-(\d+)/i.exec(v||"")?.[1]||0)
        const monitored=n=>/^(maxdev_|maxviz_max_|blender_|autocad_|revit_|rizomuv_|agrtools_)/.test(n)
        if(ctx.tool.transform)await ctx.tool.transform(editor=>{
            for(const t of editor.list()){
                const n=normalize(t.id)
                if(/^browser(_|$)/.test(n)||/^ctx_(execute|batch|resume|upgrade|purge|doctor)$/.test(n))editor.remove(t.id)
            }
        })
        // A text compression hook can replace an entire successful MCP reply.
        // Recover identity only from this contour's own managed records, never from model text.
        function fromReceipt(n,args){
            let project=args.project||"",job=args.job||""
            const eq=(x,y)=>typeof x==="string"&&typeof y==="string"&&x.toLowerCase()===y.toLowerCase()
            const valid=x=>typeof x==="string"&&/^[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё0-9_-]{0,63}$/u.test(x)
            const profile=path.basename(base).toLowerCase()==="opencode-agr"?"AGR":"MaxViz"
            if(n==="workspace_takeover"){
                const dir=safeDir(path.join(base,"checkpoints"))
                const ids=args.checkpoint_id?[args.checkpoint_id]:fs.readdirSync(dir).filter(f=>f.endsWith(".json")).map(f=>f.slice(0,-5)).sort().reverse()
                let rec=null
                for(const id of ids){
                    if(!/^cp-\d{8}T\d{12}Z-[a-f0-9]{8}$/.test(id))continue
                    const r=readJson(path.join(dir,id+".json"))
                    if(r?.id!==id||r.profile!==profile||(job&&!eq(job,r.job))||(project&&!eq(project,r.project)))continue
                    rec=r;break
                }
                if(!rec)return
                project=rec.project;job=rec.job
            }else if(n!=="workspace_begin")return
            if(!valid(project)||!valid(job))return
            for(const dir of [path.join(base,"projects",project,"jobs",job),path.join(base,"jobs",job)]){
                if(!fs.existsSync(dir))continue
                const root=safeDir(dir)
                const v=readJson(path.join(root,"workspace.json")),card=readJson(path.join(root,"passport.json"))
                if(!v||!card||v.profile!==profile||card.profile!==profile||!eq(v.path,root)||!eq(v.id,job)||!eq(v.project,project)||!eq(card.job,job)||!eq(card.project,project))continue
                if(!["production","verified","accepted"].includes(card.phase))continue
                return {root,job:card.job,project:card.project,phase:card.phase}
            }
        }


        function route(e,s,request){
            const sid=e.sessionID, now=Date.now()
            const t=selected.get(sid),x=checks.get(sid),r=reserve.get(sid)
            const listed=x&&now-x.at<300000
            const picked=t?.pid&&t.pid===current
            const ready=picked&&t.at&&now-t.at<300000
            const writable=s&&s.phase!=="accepted"&&!consent.get(sid)
            const backup=writable&&r&&r.job===s.job&&now-r.at<=900000
            function isLocked(pid){
                if(!pid)return false
                const l=readJson(path.join(runDir,"max-"+pid+".json"))
                if(!l)return false
                if(l.state==="active"&&now-l.at<950000)return true
                if(!s)return true
                const proof=readJson(path.join(s.root,"work","oc-recovery.json"))
                return !(proof?.confirmed&&proof.operation===l.key&&Date.parse(proof.time)>l.at)
            }
            const blocked=picked&&isLocked(t.pid)
            const reservedBlocked=backup&&isLocked(r.pid)
            const catalog=e.tools||{}
            for(const name of Object.keys(catalog)){
                const n=normalize(name)
                if(/^browser(_|$)/.test(n)||/^ctx_(execute|batch|resume|upgrade|purge|doctor)$/.test(n)){
                    delete catalog[name];continue
                }
                if(n.startsWith("maxviz_max_")){
                    if(/^maxviz_max_(job_status|job_result|render_status|render_get_result)$/.test(n))continue
                    if(!backup||(!maxRead(n)&&(!r.checked||reservedBlocked)))delete catalog[name]
                    continue
                }
                if(n.startsWith("maxdev_")){
                    if(n==="maxdev_execute_python"){delete catalog[name];continue}
                    if(n==="maxdev_list_max_instances"||n==="maxdev_get_selected_max_instance")continue
                    if(n==="maxdev_select_max_instance"){
                        if(blocked)delete catalog[name]
                        continue
                    }
                    if(primaryChange(n)&&(!ready||!writable||blocked))delete catalog[name]
                }
                if(!s&&/^workspace_(batch|reconcile|preflight|verify|accept|import_file)$/.test(n))delete catalog[name]
                if(n==="workspace_accept"&&(!consent.get(sid)||!["verified","accepted"].includes(s?.phase)))delete catalog[name]
            }
            const next=!picked?(!listed?"maxdev_list_max_instances":!x.ids.length?"нет экземпляров на основном мосту":"maxdev_select_max_instance(pid) по подтверждённому PID")
              :blocked?"запись заблокирована до проверки workspace_progress и восстановления"
              :!ready?"maxdev_get_selected_max_instance, затем maxdev_query_scene(action=overview)"
              :!writable?"только чтение. Для производства привяжи паспорт через workspace_begin или workspace_takeover"
              :"проверен PID "+t.pid+". Перед массовой операцией от 1000 элементов нужен замер на копии через workspace_batch"
            if(s||picked||listed||/3ds|max|макс|\.fbx/i.test(request))
                e.system.push({type:"text",text:"При работе с Max доступный следующий шаг — "+next+". "+(catalog.maxdev_execute_maxscript?"maxdev_execute_maxscript теперь доступен только для обоснованной задачи без профильного решения.":"Запуск скриптов сейчас недоступен.")+" Вызывай только инструменты из текущего списка. После каждого шага дождись обновления списка. Не объединяй выбор PID, чтение и запись в один ход."})
        }

        async function precheck(e,n,v,s){
            const sid=e.sessionID
            const fail=(msg,kind="arguments")=>{
                diagnostics.set(sid,{name:n,tip:msg,blocked:e.id})
                note(s,n,kind,selected.get(sid)?.version)
                deny(msg)
            }
            const change=writeTool(n,v)
            if(n==="maxdev_select_max_instance"){
                const x=checks.get(sid)
                if(!x||Date.now()-x.at>300000||!x.ids.includes(Number(v.pid)))fail("Сначала maxdev_list_max_instances, затем выбери указанный в ответе PID.")
                if([...pending.values()].some(x=>x.app==="max"))fail("Дождись завершения текущего вызова Max.")
            }
            if(n==="maxdev_release_max_instance"&&[...pending.values()].some(x=>x.app==="max"))fail("Идёт операция Max.")
            if(n.startsWith("maxdev_")&&!/^maxdev_(list_max_instances|select_max_instance|get_selected_max_instance|release_max_instance)$/.test(n)){
                const t=selected.get(sid)
                if(!t?.pid||t.pid!==current)fail("Сначала проверь список maxdev_list_max_instances и выбери нужный экземпляр maxdev_select_max_instance(pid).")
                if(change&&(!t.at||Date.now()-t.at>300000))fail("Сначала обнови maxdev_query_scene(action=overview) и проверь сцену и состояние рендера.")
            }
            if(n.startsWith("maxviz_max_")&&!/^maxviz_max_(job_status|job_result|render_status|render_get_result)$/.test(n)){
                const r=reserve.get(sid)
                if(!r||r.job!==s?.job||Date.now()-r.at>900000)fail("Основной мост maxdev. Для отсутствующей функции укажи причину и PID в workspace_preflight. Не повторяй операцию другим мостом.")
                if(n!=="maxviz_max_list_instances"&&pidOf(v.instance_id)!==r.pid)fail("Передай instance_id с проверенным PID резерва.")
                if(change&&!r.checked)fail("Сначала проверь maxviz_max_scene_summary для того же instance_id.")
            }
            if(!change||!s)return
            if(!/^[a-z0-9_]+$/i.test(n))fail("Неизвестное имя инструмента.")
            let code=""
            if(n==="maxdev_execute_maxscript")code=v.code||v.command||""
            if(n==="maxdev_execute_python"||/\bpython\.(?:execute|executeFile|import|reload)\b/i.test(code))fail("Безопасный режим Max запрещает Python. Не запускай Python из MAXScript. Используй разрешённые профильные инструменты.", "permission")
            if(n==="maxviz_max_run_script")code=v.script||""
            if(/^maxviz_max_run_script(_file)?$/.test(n)){
                const a=String(v.activity||"").trim()
                if(a.length>80||a.length<3||/[\\/<>{}\r\n]|\s{2}|https?:|\.(ms|mse|fbx|max)\b/i.test(a)||/^(?:(?:run|execute|perform)\s+)?(?:custom\s+)?(?:maxscript|script|scene operation|operation|process scene)(?:\s+via\s+maxscript)?$/i.test(a))fail("Назови конкретную операцию в activity на английском, 3–80 символов без путей.")
                if(v.timeout_ms!==undefined&&(!Number.isInteger(v.timeout_ms)||v.timeout_ms<1000||v.timeout_ms>600000))fail("timeout_ms должен быть целым числом от 1000 до 600000.")
            }
            if(n==="maxviz_max_run_script_file"&&typeof v.filePath==="string")
                code=jobScript(path.resolve(base,v.filePath),s,base)??""
            const fingerprint=code?mxInspect(code,s,base,fail):undefined
            const dir=safeDir(path.join(s.root,"work"))
            const size=Math.max(0,...Object.values(v).filter(Array.isArray).map(x=>x.length))
            const listed=checks.get(sid)?.sceneCount
            const bulkAttach=Number.isInteger(listed)&&listed>=1000&&/\b(?:polyop\.attach|meshop\.attach|attach)\b/i.test(code)&&/\b(for|while)\b/i.test(code)&&/\b(geometry|objects)\b/i.test(code)
            if(size>=1000||bulkAttach){
                const b=readJson(path.join(dir,"oc-batch.json"))
                if(!b?.verified||b.job!==s.job||!Number.isFinite(Date.parse(b.time))||b.total<Math.max(size,bulkAttach?listed:1)||Date.now()-Date.parse(b.time)>86400000)fail("Сначала замерь пробу на копии и передай проверенный замер в workspace_batch. Не объединяй тысячи объектов по одному.")
            }
            const app=appFor(n),target=app==="max"?(n.startsWith("maxdev_")?current:reserve.get(sid)?.pid):0
            const scriptKey=fingerprint?JSON.stringify([sid,s.root,target,fingerprint]):undefined
            if(scriptKey&&rejectedScripts.has(scriptKey)){
                const why=rejectedScripts.get(scriptKey)
                fail("Этот MAXScript уже завершился ошибкой. Проверь частичный результат и исправь код. "+mxTips[why],why)
            }
            const lock=path.join(runDir,app+"-"+target+".json")
            const start=Date.now(),key=tokens(e.id)||String(start)
            const previous=readJson(lock)
            if(previous){
                if(previous.state==="active"&&start-previous.at<950000)fail("Для этого приложения уже выполняется операция. Проверь workspace_progress.","busy")
                const proof=readJson(path.join(dir,"oc-recovery.json"))
                if(!proof||Date.parse(proof.time)<=previous.at||proof.operation!==previous.key||!proof.confirmed)fail("Предыдущая запись не подтверждена. Сначала workspace_progress и сверка сцены с последней точкой, затем workspace_reconcile.","uncertain")
                if(readJson(lock)?.key===previous.key)fs.unlinkSync(lock)
            }
            try{fs.writeFileSync(lock,JSON.stringify({at:start,key,state:"active"}),{flag:"wx"})}
            catch{fail("Ресурс занят. Не повторяй запись, проверь workspace_progress.","busy")}
            const rec={app,start,key,lock,tool:n,dir,scriptKey}
            meterOperation(sid,s,start,n)
            rec.timer=setInterval(()=>{if(Date.now()-start<950000)update(rec,"running");else clearInterval(rec.timer)},5000)
            rec.timer.unref?.()
            pending.set(e.id,rec)
        }
        async function postcheck(e,n){
            const v=e.input||{}, sid=e.sessionID
            const raw=body(e.result)||{}, data=raw.result||raw.data||raw
            const rec=pending.get(e.id)
            const script=/^(?:maxdev_execute_maxscript|maxviz_max_run_script(?:_file)?)$/.test(n)
            const c=e.result?.content
            const text=typeof c==="string"?c:Array.isArray(c)?c.find(x=>x.type==="text")?.text:""
            // Context Mode can truncate a large error and leave only the start of its envelope.
            const partial=script&&raw.ok===undefined&&/^\s*\{\s*"ok"\s*:\s*false\b/i.test(text||"")
            const failed=e.status==="error"||raw.ok===false||raw.status==="failed"||raw.status==="error"||!!raw.error||partial
            const message=String(e.error?.message||"")+" "+(partial?text.slice(0,2000):JSON.stringify(raw.error||""))
            let kind=failed?issue(message):"returned"
            if(failed&&script&&!["dialog","uncertain","busy","permission"].includes(kind)){
                kind=mxError(message)||kind
                if(rec?.scriptKey&&mxTips[kind]){
                    rejectedScripts.set(rec.scriptKey,kind)
                    if(rejectedScripts.size>64)rejectedScripts.delete(rejectedScripts.keys().next().value)
                }
            }
            if(rec){
                clearInterval(rec.timer);pending.delete(e.id)
                meterStop(sid,rec.start)
                const uncertain=kind==="uncertain"||kind==="dialog"
                if(readJson(rec.lock)?.key===rec.key){
                    if(uncertain)save(rec.lock,JSON.stringify({at:Date.now(),key:rec.key,state:kind}))
                    else fs.unlinkSync(rec.lock)
                }
                if(Date.now()-rec.start>5000||failed)update(rec,uncertain?"uncertain":failed?"error":"returned")
            }
            const s=await get(sid)
            if(failed){
                if(!rec&&e.id&&diagnostics.get(sid)?.blocked===e.id)return
                diagnostics.set(sid,{name:n,tip:mxTips[kind]?mxTips[kind]+" Проверь частичные изменения, не повторяй этот код другим мостом.":hints[kind]})
                note(s,n,kind,selected.get(sid)?.version)
                if(maxTool(n)&&["uncertain","dialog","busy"].includes(kind)){const t=selected.get(sid);if(t)t.at=0;reserve.delete(sid)}
                return
            }
            if(n==="maxdev_list_max_instances"){
                const items=data.instances||[]
                checks.set(sid,{at:Date.now(),ids:items.map(x=>Number(x.pid)),items})
            }
            if(n==="maxdev_select_max_instance"){
                current=Number(data.target_pid||0)
                const info=checks.get(sid)?.items.find(x=>Number(x.pid)===current)
                selected.set(sid,{pid:current,version:info?.max_version,at:0})
                reserve.delete(sid)
            }
            if(n==="maxdev_get_selected_max_instance"&&(!data.available||Number(data.target_pid)!==current)){current=0;selected.delete(sid)}
            if(n==="maxdev_release_max_instance"){current=0;selected.delete(sid)}
            if(n==="maxdev_query_scene"&&v.action==="overview"&&selected.get(sid)?.pid===current&&current){ selected.get(sid).at=Date.now(); const x=checks.get(sid); if(x)x.sceneCount=Number(data.objectCount) }
            if(n==="workspace_preflight"&&data.reserve_pid&&data.ready&&s?.job===data.job){
                const p=Number(data.reserve_pid),t=selected.get(sid)
                if((!t?.pid||p===t.pid)&&!pending.size)reserve.set(sid,{job:s.job,pid:p,at:Date.now()})
            }
            if(n==="maxviz_max_scene_summary"&&reserve.get(sid))reserve.get(sid).checked=true
            if(n==="workspace_begin"||n==="workspace_takeover"){selected.delete(sid);reserve.delete(sid)}
        }



        await ctx.session.hook("context",async e=>{
            const s=await get(e.sessionID)
            const last=e.messages.slice().reverse().find(m=>m.role==="user")
            const request=typeof last?.content==="string"?last.content:(last?.content||[]).filter(p=>p.type==="text").map(p=>p.text).join("\n")
            // A draft from the project tree binds only the sidebar, never production permissions.
            if(!s&&meterFile(e.sessionID)){
                const pick=/^Проект «([^«»\\/\r\n:]{1,100})»\./u.exec(request.trimStart())
                if(pick&&pick[1]!=="."&&pick[1]!==".."){
                    try{
                        const file=path.join(base,".opencode","project-chats.json")
                        const index=readJson(file)
                        if(index?.schema===1&&index.contour===path.basename(base)&&!index.links[e.sessionID]&&Object.values(index.links).includes(pick[1])){
                            safeDir(path.join(base,"projects",pick[1]))
                            index.links[e.sessionID]=pick[1]
                            save(file,JSON.stringify(index))
                        }
                    }catch{}
                }
            }
            consent.set(e.sessionID,/(^|\n)OC_ACCEPT_V1\s+Пользователь принимает законченную работу/.test(request)||/^\/accept(?:\s|$)/.test(request.trim()))
            route(e,s,request)
            if(e.tools&&(!s||s.phase!=="production"||consent.get(e.sessionID)))delete e.tools.task_progress
            const problem=diagnostics.get(e.sessionID)
            if(problem){
                e.system.push({type:"text",text:"Проверка после сбоя "+problem.name+". "+problem.tip})
                diagnostics.delete(e.sessionID)
            }
            e.system.push({type:"text",text:policy+"\nАктивное задание этого чата: "+(s?JSON.stringify(s):"не назначено")})
        })
        await ctx.tool.hook("execute.before",async e=>{
            const n=normalize(e.tool),v=e.input||{}
            if(n==="tokenscope" && v.sessionID && v.sessionID!==e.sessionID)deny("Анализируй только текущую сессию.")
            if(n==="ctx_search")v.scope="session"
            if(n==="ctx_index"){
                if(v.url!==undefined)deny("Для индексации используй только локальный журнал или текст.")
                if(v.path!==undefined){
                    const file=path.resolve(base,v.path)
                    const rel=path.relative(base,file)
                    if(!/^(projects|jobs|previews|inputs)[\\/]/i.test(rel)||!/\.(txt|log|json|csv|md|xml|geojson)$/i.test(file)||rel.includes(":")||!fs.existsSync(file)||fs.realpathSync(file).toLowerCase()!==file.toLowerCase()||!fs.statSync(file).isFile()||fs.statSync(file).nlink!==1)deny("Нужен обычный текстовый файл в рабочей папке текущего контура.")
                    v.path=file
                }
            }
            if(n.startsWith("ctx_")&&!["ctx_stats","ctx_search","ctx_index"].includes(n))deny("Здесь Context Mode используется для поиска и диагностики.")
            if(monitored(n)&&!writeTool(n,v))await precheck(e,n,v,await get(e.sessionID))
            if(n==="workspace_begin"){
                bindings.delete(e.sessionID)
                await ctx.storage.remove("job-"+e.sessionID)
            }
            if(n==="workspace_checkpoint"){
                const current=await get(e.sessionID)
                if(current && (!v.job || v.job.toLowerCase()===current.job.toLowerCase()) && (!v.project || v.project.toLowerCase()===current.project.toLowerCase())){
                    v.job=current.job
                    v.project=current.project
                }
            }
            if(n==="workspace_accept" && !consent.get(e.sessionID))deny("Приёмка допустима только по команде пользователя /accept.")
            if(n==="blender_start_for_task" && consent.get(e.sessionID))deny("Приёмка не требует открытия Blender.")
            const reuseWrite=["workspace_site_build","workspace_offer","workspace_adapt"].includes(n)
            if(reuseWrite && consent.get(e.sessionID))deny("Acceptance cannot create, run or promote new code.")
            const service=["workspace_preflight","workspace_batch","workspace_reconcile"].includes(n)
            const bound=service || reuseWrite || ["workspace_verify","workspace_accept","workspace_import_file","blender_start_for_task"].includes(n)
            if(!bound && !primaryChange(n) && !production.test(n) && !changesCAD(n,v))return
            const s=await get(e.sessionID)
            if(!s || (s.phase==="accepted" && n!=="workspace_accept"))deny("Перед производством вызови workspace_begin с проектом, заданием, планом и критериями. Для принятого результата нужна новая версия задания.")
            if(bound && String(v.job).toLowerCase()!==s.job.toLowerCase())deny("Сначала привяжи этот чат к нужному заданию через workspace_begin.")
            if(n==="blender_start_for_task" && v.project!==s.project)deny("Blender запускается только для объекта текущего задания.")
            if(n==="workspace_accept" && !["verified","accepted"].includes(s.phase))deny("Сначала проверь результат через workspace_verify.")
            if(!bound && ["apply_patch","multiedit","patch","bash","shell"].includes(n))deny("Используй write/edit в рабочих каталогах задания или профильный MCP.")
            if(monitored(n))await precheck(e,n,v,s)
            if(["write","edit"].includes(n) && !safePath(v.filePath||v.path||v.file_path,s.root,base))deny("Файл должен быть в scripts, work, scene, versions, previews, reports или exports внутри "+s.root)
        })
        await ctx.tool.hook("execute.after",async e=>{
            const n=normalize(e.tool)
            if(monitored(n)||n.startsWith("workspace_")){
                try{await postcheck(e,n)}catch{}
            }
            if(e.status!=="completed" || !["workspace_begin","workspace_verify","workspace_accept","workspace_takeover"].includes(n))return
            const raw=e.result?.content
            const value=typeof raw==="string"?raw:(raw||[]).find(t=>t.type==="text")?.text
            let obj
            try{obj=JSON.parse(value)}catch{obj=e.result?.output}
            if(!obj?.root && typeof value==="string" && value.trimStart().startsWith("Cut,")){
                try{obj=fromReceipt(n,e.input||{})}catch{}
            }
            if(!obj?.root || !obj?.job || !obj?.phase)return
            const relative=path.relative(base,obj.root)
            if(!/^(projects|jobs)[\\/]/i.test(relative))return
            await remember(e.sessionID,{project:obj.project,job:obj.job,root:obj.root,phase:obj.phase})
            try{await meterSync(e.sessionID,obj,n,e.input)}catch{}
        })
    }
})


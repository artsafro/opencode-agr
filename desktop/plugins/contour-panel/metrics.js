// Only compact summaries survive the request. Tool arguments and reasoning are never rendered.
const labels={files:"Файлы",media:"Изображения и медиа",codemode:"Вызовы и результаты",cm_catalog:"Каталог инструментов",
    reasoning:"Рассуждения",chat:"Диалог",agents_global:"Инструкции агента",agents_local:"Правила проекта",
    mcp:"MCP",baseline:"Системные инструкции",skills:"Навыки",tools:"Инструменты",system:"Система",summary:"Сводки"}
const colors=["#65b2ff","#59c9b0","#c197fa","#e9b36b","#f48485","#87c9dc","#8fa0c2"]
const pct=(n,d)=>d>0?Math.round(n/d*1000)/10:0
function split(u){
    const list=(u.buckets||[]).filter(b=>Number.isFinite(b.tokens)&&b.tokens>0).slice().sort((a,b)=>b.tokens-a.tokens)
    return {sum:list.reduce((n,b)=>n+b.tokens,0),parts:list.map((b,i)=>({id:b.id,title:labels[b.id]||b.id,tokens:b.tokens,color:colors[i%colors.length]}))}
}
const crop=(s,n)=>{s=String(s||"").replace(/\s+/g," ").trim();return s.length>n?s.slice(0,n-1)+"…":s}
function preview(v,n){
    return /(?:sk-|ghp_|github_pat_)[\w-]{10}|password|api[_ -]?key|bearer\s|пароль|секрет|access[_ -]?token/i.test(v||"")?"Текст скрыт":crop(v,n)
}
function reason(s){
    if(/timeout|time[ds]? out|тайм.?аут/i.test(s))return "Тайм-аут. Сверьте сцену и журнал до повтора."
    if(/denied|permission|forbidden|отказано/i.test(s))return "Нет разрешения. Проверьте доступ."
    if(/refused|disconnect|unreachable|broken pipe|ECONN/i.test(s))return "Нет соединения. Проверьте мост и приложение."
    if(/dialog|modal/i.test(s))return "Проверьте диалог в приложении."
    if(/cancel|abort/i.test(s))return "Вызов прерван"
    if(/argument|invalid|schema/i.test(s))return "Проверьте параметры инструмента."
    if(/read past end of file/i.test(s))return "Чтение за концом файла. Проверьте формат и число строк."
    if(/syntax error/i.test(s))return "Синтаксическая ошибка. Проверьте строку скрипта в сообщении."
    if(/call needs function or class/i.test(s))return "Вместо функции передан объект. Проверьте имя и тип переменной."
    if(/type error/i.test(s))return "Неверный тип значения. Сверьте его с параметрами вызова."
    if(/MAXScriptError/i.test(s))return "Ошибка MAXScript. Проверьте место остановки до повтора."
    return "Ошибка вызова. Нажмите, чтобы перейти к сообщению."
}
const milestones={workspace_begin:"Начало задания",workspace_verify:"Проверка",workspace_accept:"Приёмка",workspace_checkpoint:"Чекпоинт",workspace_takeover:"Возобновление"}
function digest(data){
    const rows=[],calls=[]
    let last=0,model=null,phase="",latest=""
    for(const m of data){
        const t=m.time||{},at=t.created||0
        last=Math.max(last,t.completed||0,t.streamed||0,t.firstToken||0,at)
        if(!latest)latest=m.type
        if(m.type==="user")rows.push({kind:"prompt",title:preview(m.text,142)||"Запрос",at,id:m.id})
        if(m.type==="compaction")rows.push({kind:"point",title:"Сжатие контекста",at,id:m.id})
        if(m.type!=="assistant")continue
        const parts=m.content||[]
        const answer=parts.filter(x=>x.type==="text"&&x.text).map(p=>p.text).join(" ")
        if(answer&&m.finish!=="tool-calls")rows.push({kind:"reply",title:preview(answer,108),at,id:m.id})
        if(!phase&&latest==="assistant")phase=t.completed?"Следующий шаг":answer?"Пишет ответ":parts.some(p=>p.type==="reasoning")?"Обдумывает":"Ждёт модель"
        if(!model&&m.tokens&&t.completed&&t.firstToken&&t.created&&m.tokens.output>0){
            const elapsed=t.completed-t.firstToken
            model={wait:Math.max(0,t.firstToken-t.created)/1000,speed:elapsed>=500?Math.round(1000*m.tokens.output/elapsed):0,output:m.tokens.output}
        }
        for(const p of parts.slice().reverse()){
            if(p.type!=="tool"||!p.state)continue
            const a=p.state,b=p.time||{},start=b.ran||b.created||at,end=b.completed||0
            last=Math.max(last,start,end)
            const raw=a.content?.[0]?.text||""
            let result=null
            if(typeof raw==="string"&&raw.length<160000&&raw.trimStart().startsWith("{"))try{result=JSON.parse(raw)}catch{}
            const failed=["error","failed","cancelled","canceled"].includes(a.status)||result?.ok===false||result?.success===false
            const active=!failed&&a.status!=="completed"&&!end
            const title=p.name||"Инструмент"
            const note=failed?reason(JSON.stringify(a.error||result?.error||"").slice(0,3000)):""
            const item={title,at:start,end,active,failed,note,id:m.id,uid:p.id||m.id+title}
            calls.push(item)
            if(failed)rows.push({...item,kind:"error"})
            else if(milestones[title]&&!active){
                const cp=result?.id||result?.checkpoint_id||a.input?.checkpoint_id||""
                const key=/^cp-\d{8}T\d{12}Z-[a-f0-9]{8}$/.test(cp)?cp:""
                const name=title==="workspace_checkpoint"&&a.input?.kind==="handover"?"Передача":milestones[title]
                rows.push({...item,title:name,kind:"point",cp:key,detail:preview(a.input?.goal||result?.job||a.input?.job,96)})
            }
        }
    }
    return {rows,calls,last,model,phase,latest}
}
function status(s,feed,now,signalAt,operationAt){
    const wait={"waiting-question":"Нужен ваш ответ","waiting-permission":"Ждёт разрешения",error:"Ошибка сессии"}[s.status]
    const current=s.busy&&feed.calls.find(c=>c.active)
    const since=Math.max(feed.last||0,signalAt||0,operationAt||0)
    const silent=since?Math.max(0,Math.floor((now-since)/1000)):0
    const stale=!!(s.busy&&!wait&&silent>=60)
    return {current,silent,stale,since,heading:wait||(!s.busy?"Сейчас нет активных вызовов":current?"Выполняется инструмент":feed.phase||"В работе"),
        color:wait||stale?"#e9ac5c":s.busy?"#65b2ff":"#58cbb7"}
}
module.exports={split,pct,crop,preview,digest,status}

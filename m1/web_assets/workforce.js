"use strict";
const view = $("view"), notice = $("message");
const sectionsIcons = {requests:"list",inventory:"box",board:"list",exceptions:"alert",followup:"clock",
    managerCash:"cash",dailyCod:"list",riderCash:"cash",tasks:"box",security:"shield",refresh:"refresh",logout:"logout"};
let selectedOrder, focusAfter, loginMode, signedInName;
const auth = "/v1/workforce/", staff = "/v1/staff/", vendor = "/v1/vendor/";
const tasks = staff+"delivery/tasks", orders = staff+"delivery/orders";
let session, csrf, tab, busy = false, retry, idleTimer, refreshTimer, epoch = 0;
let passiveRead=false, refreshQueued=false;
const liveQueue=()=>tab==="tasks" || tab==="requests";
function status(message="",error=false) {
    notice.className = error ? "error" : "";
    notice.textContent = message;
}
function button(id,fn,cls="") {
    const node = el("button",t(id),cls);
    if (sectionsIcons[id]) node.prepend(icon(sectionsIcons[id]));
    node.type = "button";
    node.dataset.action = id;
    node.onclick = () => run(fn);
    return node;
}
function field(box,name,type="text",value="") {
    const label = el("label",t(name));
    const input = el("input");
    input.type = type;
    input.name = name;
    input.value = value;
    input.autocomplete = "off";
    input.required = true;
    if (type==="number") {input.min="0";input.inputMode="numeric";}
    if (name==="code" || name==="proof") {input.inputMode="numeric";input.maxLength=6;input.pattern="[0-9]{6}";}
    label.append(input);
    box.append(label);
    return input;
}
function select(box,key,values) {
    const label = el("label",t(key)), input = el("select");
    input.name = key;
    for (const [value,text] of values) input.append(new Option(text,value));
    label.append(input);
    box.append(label);
    return input;
}
async function request(path,data,method="POST",key) {
    const options = {credentials:"same-origin",mode:"same-origin",cache:"no-store",signal:AbortSignal.timeout(16000)};
    if (data!==undefined) {
        csrf ??= (await request(auth+"csrf")).csrfToken;
        options.method = method;
        options.headers = {"Content-Type":"application/json","X-CSRFToken":csrf};
        if (key) options.headers["Idempotency-Key"] = key;
        options.body = JSON.stringify(data);
    }
    if (passiveRead && data===undefined) options.headers={"X-ODE-Refresh":"passive"};
    const response = await fetch(path,options);
    const result = await response.json();
    // Authentication can rotate the cookie. Never auto-replay a rejected or uncertain write.
    if ((data!==undefined && path.startsWith(auth)) || result.error==="csrf_denied") csrf=null;
    if (!response.ok) throw Object.assign(new Error(),{status:response.status,reason:result.error,onHold:result.onHold});
    return result;
}
function forget() {
    epoch++;
    refreshQueued=false;
    session = csrf = tab = retry = selectedOrder = signedInName = null;
    $("identity").replaceChildren();
    $("exit").replaceChildren();
    clearTimeout(idleTimer);
    clearTimeout(refreshTimer);
    if (dialog.open) dialog.close();
    $("confirm-info").textContent="";
    view.replaceChildren();
    status();
}
function armTimeout() {
    clearTimeout(idleTimer);
    idleTimer = setTimeout(() => {forget(); signIn(); status(t("expired"),true);},session.idleSeconds*1000);
}
async function run(fn,passive=false) {
    if (busy) return;
    busy = true;
    passiveRead=passive;
    const before = epoch;
    focusAfter = document.activeElement;
    view.inert = $("exit").inert = true;
    $("language").disabled = true;
    status(t("working"));
    try {
        await fn();
        if (session && !passive) armTimeout();
        if (notice.textContent===t("working")) status();
    } catch (err) {
        if (before!==epoch && retry?.invalidated) return;
        if (err.status===401 && session && (tab!=="security" ||
                !await request(auth+"session").then(s=>s.principalId===session.principalId).catch(()=>false))) {
            forget(); signIn(); status(t("expired"),true);
        } else if (retry && (!err.status || err.status>=500)) {
            if (before===epoch && !retry.invalidated) showRetry();
            else view.replaceChildren(button("refresh",start));
        } else {
            retry = null;
            const message = err.onHold ? "held" : err.reason==="invalid_password" ? "weak" :
                err.status===401 ? "invalid" : err.status===429 ? "limit" : err.status===403 ? "denied" :
                Object.hasOwn(words,err.reason) ? err.reason :
                err.status===409 || err.status===404 ? "stale" : err.status===400 ? "checkFields" :
                err.reason==="factor_unavailable" ? "keyError" : err.message || "network";
            if (session && [403,404,409].includes(err.status)) {
                view.replaceChildren();
                try { await start(); } catch { view.replaceChildren(button("refresh",start)); }
            } else if ((!err.status || err.status>=500) && (session || !view.childElementCount)) {
                view.replaceChildren(button("refresh",start));
            }
            status(t(words[message] ? message : "network"),true);
        }
    } finally {
        passiveRead=false;
        busy = false; view.inert = $("exit").inert = false;
        if (focusAfter?.tagName==="H1" || focusAfter?.tagName==="H2") focusHeading(focusAfter);
        else if (focusAfter?.isConnected) focusAfter.focus({preventScroll:true});
        if (notice.classList.contains("error")) notice.scrollIntoView({block:"nearest"});
        // Language changes rebuild the screen. Do not discard a one-time setup key or pending retry.
        $("language").disabled = Boolean(view.querySelector("output") || retry);
        if (before!==epoch && !session && !view.childElementCount) signIn();
        if (refreshQueued && session && !document.hidden) revalidate();
    }
}
function showRetry() {
    status(t("uncertain"),true);
    view.replaceChildren(el("p",retry.info,"note"),group("actions",button("retry",retry.send),button("check",async()=>{
        retry=null; await start();
    },"light")));
}
function signIn(mode="login",setup=null) {
    clearTimeout(refreshTimer);
    loginMode=mode;
    $("identity").replaceChildren();
    $("exit").replaceChildren();
    const form = el("form","","card stack");
    form.autocomplete="off";
    if (!setup) form.append(languageChoices());
    form.append(group("inline",group("pict",icon("shield")),
        group("",el("p",t("brand"),"kicker"),el("h1",t(mode)))));
    const confirm = mode.startsWith("confirm");
    if (setup) {
        form.append(el("p",t("setup")),el("output",setup.setupKey),el("p",t("setupHelp"),"minor"));
    }
    if (!confirm) field(form,"loginName").autocapitalize="none";
    if (mode==="activate") field(form,"invitation","password");
    if (!confirm || mode==="confirm-migration") field(form,"password","password").maxLength=128;
    if (mode==="activate") form.append(el("p",t("passwordHelp"),"minor"));
    if (mode==="confirm-migration") field(form,"legacyCode","password");
    if (mode==="login" || confirm) field(form,"code","password");
    const submit = el("button",t(mode));
    submit.dataset.action = mode;
    form.append(group("actions",submit));
    if (!confirm) form.append(group("actions",...["login","activate","migrate-factor"].filter(m=>m!==mode)
        .map(m=>button(m,()=>signIn(m),"light"))));
    else form.append(group("actions",button("logout",logout,"light")));
    form.onsubmit = e => {
        e.preventDefault();
        run(async()=>{
            const data = Object.fromEntries(new FormData(form));
            if (data.loginName) {data.login=data.loginName.trim(); delete data.loginName;}
            for (const input of form.querySelectorAll("input[type=password]")) input.value="";
            const result = await request(auth+mode,data);
            if (data.login) signedInName=data.login.toLowerCase();
            if (result.confirmationRequired) {
                signIn(mode==="activate"?"confirm":"confirm-migration",result);
                return;
            }
            view.replaceChildren();
            await start();
        });
    };
    view.replaceChildren(form);
    focusAfter=form.querySelector("h1");
}
async function logout(all=false) {
    await request(auth+(all?"logout-all":"logout"),{});
    forget(); signIn();
}
async function start() {
    const previous=session?.principalId, generation=epoch;
    try {
        csrf ??= (await request(auth+"csrf")).csrfToken;
        const current=await request(auth+"session");
        if (generation!==epoch) return;
        if (previous && previous!==current.principalId) {
            forget(); signIn(); status(t("expired"),true); return;
        }
        session=current;
    }
    catch (err) {
        if (err.status!==401) throw err;
        forget(); signIn(); return;
    }
    // Never infer success or silently repeat a write after an interruption.
    if (retry?.assignment) {
        const {id,version}=retry.assignment;
        const task=await request(auth+"tasks/"+id);
        if (generation!==epoch) return;
        if (task.task!=="assigned" || task.assignmentVersion!==version) retry=null;
        else retry.info="#"+short(task.orderId)+" · "+t("seenHelp");
    }
    if (retry) {
        retry.invalidated=false;
        showRetry();
        return;
    }
    if (!previous || !["exceptions","followup","dailyCod","requests","tasks"].includes(tab)) tab = null;
    await load();
}
function security(box) {
    for (const op of ["replace-factor","change-password","logout-all"]) {
        const card=el("article","","panel"), form=el("form","","stack");
        form.autocomplete="off";
        card.append(el("h2",t(op)),form);
        box.append(card);
        const submit=el("button",t(op),op==="logout-all"?"danger":"");
        submit.dataset.action=op;
        if (op==="logout-all") {
            form.append(el("p",t("revokeAll")),submit);
            form.onsubmit=event=>{
                event.preventDefault();
                run(async()=>{if (await confirmAction(op,t("revokeAll"))) await logout(true);});
            };
            continue;
        }
        form.append(el("p",t("securityHelp")));
        const password=field(form,"password","password");
        password.maxLength=128;
        const code=field(form,"code","password");
        let next, repeat;
        if (op==="change-password") {
            next=field(form,"newPassword","password");
            form.append(el("p",t("passwordHelp"),"minor"));
            repeat=field(form,"confirmPassword","password");
            next.minLength=repeat.minLength=15;
            next.maxLength=repeat.maxLength=128;
        }
        form.append(submit);
        form.onsubmit=event=>{
            event.preventDefault();
            if (!form.reportValidity()) return;
            const validLength=value=>value.trim() && [...value].length>=15 && [...value].length<=128 && !value.includes("\0");
            if (!validLength(password.value)) {
                status(t("passwordHelp"),true); password.focus(); return;
            }
            if (next) {
                const value=next.value;
                if (!validLength(value) || /^\p{Number}+$/u.test(value) || value===password.value ||
                    (signedInName && value.toLowerCase().includes(signedInName))) {
                    status(t("passwordHelp"),true); next.focus(); return;
                }
                if (value!==repeat.value) {
                    status(t("mismatch"),true); repeat.focus(); return;
                }
            }
            run(async()=>{
                if (next && !await confirmAction(op,t("revokeAll"))) return;
                const data={password:password.value,code:code.value};
                if (next) data.newPassword=next.value;
                password.value=code.value="";
                const result=await request(auth+op,data);
                if (result.setupKey) signIn("confirm-replacement",result);
                else {forget(); signIn();}
            });
        };
    }
}
async function pages(path,fieldName) {
    let next = null, values = [];
    do {
        const result = await request(path+(next?"?after="+encodeURIComponent(next):""));
        values.push(...result[fieldName]);
        next=result.next;
    } while(next);
    return values;
}
async function command(action,info,path,body,method="POST",onConfirm) {
    const generation=epoch;
    if (!await confirmAction(action,info) || generation!==epoch || !session) return;
    onConfirm?.();
    const key = crypto.randomUUID(), principal = session.principalId;
    async function send(replay=false) {
        const attempt=epoch;
        if (replay && (await request(auth+"session")).principalId!==principal) throw Object.assign(new Error(),{status:401});
        if (!session || session.principalId!==principal || attempt!==epoch) return;
        const result=await request(path,body,method,key);
        retry=null;
        if (!session || attempt!==epoch) return;
        await load();
        status(t(result.result==="delivered" ? "delivered" : "recorded"));
    }
    retry={info,send:()=>send(true)};
    if (action==="markSeen") retry.assignment={id:path.split("/").at(-2),version:body.assignmentVersion};
    await send();
}
function card(box,id,state) {
    const item = el("article");
    item.dataset.order=id;
    item.append(group("row ref",el("h2","#"+short(id)),badge(state)));
    box.append(item);
    return item;
}
const lines = item => item.items || [item];
const manifest = item => lines(item).map(({offerId,quantity})=>({offerId,quantity}));
function goods(box,item,check=false) {
    const list=el("ul"), checks=[];
    if (check) box.append(el("p",t("verifyItems"),"minor"));
    for (const line of lines(item)) {
        const row=el("li"), label=el(check?"label":"div","",check?"check":"inline");
        if (check) {
            const tick=el("input");
            tick.type="checkbox";
            label.append(tick);
            checks.push(tick);
        }
        label.append(group("pict",icon("box")),group("description",el("b",line.quantity+" × "+line.name),el("small",line.pack)));
        if (line.unitPaise!=null) label.append(el("strong",money(line.unitPaise)+" "+t("each")));
        row.append(label);
        list.append(row);
    }
    box.append(list);
    return submit=>{
        const change=()=>submit.disabled=checks.some(input=>!input.checked);
        for (const input of checks) input.onchange=change;
        change();
        box.append(group("actions",submit));
    };
}
function quantity(input) {
    if (!input.reportValidity() || !Number.isSafeInteger(input.valueAsNumber)) throw new Error("checkFields");
    return input.valueAsNumber;
}
function amount(box,key,paise) {
    const input = field(box,key,"text",(paise/100).toFixed(2));
    input.inputMode="decimal";
    return ()=>{
        if (!/^\d{1,12}(\.\d{1,2})?$/.test(input.value)) throw new Error("checkFields");
        const [whole,part=""] = input.value.split(".");
        return Number(whole+part.padEnd(2,"0"));
    };
}
async function inventory(box) {
    for (const o of await pages(vendor+"offers","offers")) {
        const item=el("article","","stock");
        item.dataset.offer=o.offerId;
        item.append(el("p",o.seller,"kicker"),group("inline",group("pict",icon("box")),
            group("description",el("h2",o.name),el("small",o.pack)),el("strong",money(o.unitPaise))));
        const input=field(item,"units","number",o.indicativeQuantity??"");
        item.append(group("actions",button("report",()=>{
            const units=quantity(input);
            return command("report",o.name+" · "+units,vendor+"offers/"+o.offerId+"/availability",
                {expectedVersion:o.version,indicativeQuantity:units},"PUT");
        })));
        box.append(item);
    }
}
function localStamp(value) {
    return new Date(value).toLocaleString(lang+"-IN",{timeZone:"Asia/Kolkata",dateStyle:"medium",timeStyle:"medium"});
}
function managerStep(item,o,action) {
    if (o.elapsedSeconds!=null) item.append(pair("elapsed",Math.floor(o.elapsedSeconds/60)+" "+t("min")));
    item.append(el("p",t("manager")+" · "+t(action),"note next-step"));
}
function reviewReport(item,o) {
    if (!Object.hasOwn(o,"reviewedAt")) return;
    if (o.reviewedAt) item.append(pair("reviewOnly",localStamp(o.reviewedAt)));
    else item.append(button("reviewReport",()=>command("reviewReport","#"+short(o.orderId)+" · "+t("reviewOnly"),
        staff+"followup/"+o.orderId+"/review",{expectedVersion:o.version}),"light"));
}
async function vendorOrders(box,exceptions=false) {
    const entries=await pages(exceptions?staff+"partner-exceptions":vendor+"requests","requests");
    const priority=entry=>({pending:0,accepted:1,ready:2}[entry.partnerState]??3);
    entries.sort((a,b)=>exceptions ? b.elapsedSeconds-a.elapsedSeconds :
        priority(a)-priority(b) || timestamp(a.respondBy)-timestamp(b.respondBy));
    for (const o of entries) {
        const label=exceptions && !o.decidedAt ? "unanswered" : o.holdDetail || o.partnerState;
        const item=card(box,o.orderId,label), path=vendor+"requests/"+o.orderId+"/";
        const ref="#"+short(o.orderId), version={expectedVersion:o.version};
        item.append(labelled("store",o.seller));
        if (o.readyEstimate && ["accepted","ready"].includes(o.partnerState)) item.append(pair("readyAt",time(o.readyEstimate),"minor"));
        if (exceptions) {
            if (o.decidedAt) item.append(pair("since",localStamp(o.decidedAt)));
            if (o.partnerState==="late") item.append(pair("replyBy",localStamp(o.respondBy)));
            managerStep(item,o,!o.decidedAt ? "checkReply" : "reviewHold");
            reviewReport(item,o);
            goods(item,o);
            continue;
        }
        const report=()=>item.append(button("reportShortage",()=>command("reportShortage",
            ref+" · "+t("shortageHelp"),path+"shortage",version),"danger"));
        if (o.partnerState==="late") {
            item.dataset.attention="late";
            item.append(pair("replyBy",localStamp(o.respondBy)),el("p",t("lateHelp"),"note"));
            goods(item,o);
        } else if (o.partnerState==="pending") {
            item.append(labelled("clock",t("replyBy")+" "+localStamp(o.respondBy),"inline note"));
            goods(item,o);
            const prep=field(item,"minutes","number");
            prep.min="1";
            prep.max="1440";
            const choices=group("actions choices");
            const update=()=>{
                for (const n of choices.children) n.setAttribute("aria-pressed",String(n.value===prep.value));
            };
            for (const minutes of [5,10,15,20]) {
                const option=el("button",minutes+" "+t("min"),"outline");
                option.value=minutes;
                option.onclick=()=>{prep.value=minutes;prep.setCustomValidity("");update();};
                choices.append(option);
            }
            prep.oninput=update;
            update();
            item.append(choices,group("actions",button("accept",()=>{
                const prepMinutes=quantity(prep);
                return command("accept",ref+" · "+prepMinutes+" "+t("min"),path+"accept",{...version,prepMinutes});
            }),button("decline",()=>command("decline",ref,path+"decline",version),"danger")));
            report();
        } else if (o.partnerState==="accepted") {
            report();
            const checklist=goods(item,o,true);
            checklist(button("pack",()=>command("pack",ref+" · "+t("packConfirm"),path+"ready",
                {...version,items:manifest(o),packedAndChecked:true})));
        } else if (o.partnerState==="ready") {
            let collection;
            try {collection=await request(path+"collection");}
            catch(err) {if (err.status!==409) throw err;}
            if (collection) item.append(pair("rider",short(collection.riderId)));
            if (!collection?.handedOver) report();
            if (!collection || collection.handedOver) {
                goods(item,o);
                item.append(el("p",t(collection?"waitPickup":"waitRider"),"note"));
                continue;
            }
            const riderId=collection.riderId, checklist=goods(item,o,true);
            checklist(button("release",()=>command("release",ref+" · "+t("rider")+" "+short(riderId),path+"collection",
                {expectedVersion:collection.version,riderId,items:manifest(o),handedOver:true})));
        } else goods(item,o);
    }
}
function timestamp(value) {
    const parsed=Date.parse(value);
    return Number.isFinite(parsed)?parsed:Number.MAX_SAFE_INTEGER;
}
function compareOrders(a,b) {
    const urgency=o=>o.task==="failed"?0:({late:0,declined:0,failed:0,stock_shortage:0,window_unavailable:0,
        packed:1,ready:1,accepted:2,pending:3}[o.progress]??4);
    return urgency(a)-urgency(b) || timestamp(a.readyEstimate)-timestamp(b.readyEstimate) || a.orderId.localeCompare(b.orderId);
}
async function managerBoard(box) {
    const {sites}=await request(staff+"intake");
    for (const site of sites) box.append(el("p",t("site")+" "+short(site.siteId)+" · "+
        t(site.paused?"intake_paused":"intake_open"),site.paused?"note":"minor"));
    const entries=await pages(auth+"board","orders");
    entries.sort(compareOrders);
    if (!entries.length) {box.append(empty("empty",sectionsIcons.board)); return;}
    const queue=group("queue"), detail=group("detail");
    box.append(group("board",queue,detail));
    const boardStatus=o=>o.progress==="stock_shortage" ? o.progress : o.task || o.holdDetail || o.progress;
    const followupButton=()=>button("followup",async()=>{tab="followup"; await load();},"light");
    function selectOrder(o) {
        selectedOrder=o.orderId;
        for (const link of queue.children) link.setAttribute("aria-pressed",String(link.dataset.select===selectedOrder));
        detail.replaceChildren();
        const state=boardStatus(o);
        const item=card(detail,o.orderId,state), ref="#"+short(o.orderId);
        item.append(group("inline",group("pict",icon("store")),group("",el("h3",o.seller),el("small",t(o.holdDetail || o.progress)))));
        if (o.progress==="pending") item.append(pair("replyBy",localStamp(o.respondBy)));
        if (o.readyEstimate && state!=="stock_shortage") item.append(pair("readyAt",time(o.readyEstimate)));
        if (o.riderId) item.append(pair("rider",short(o.riderId)));
        // A shortage can freeze an existing assignment before the shop releases the parcel.
        if (state==="stock_shortage") {
            managerStep(item,o,"reviewHold");
            item.append(followupButton());
            return;
        }
        if (o.task==="assigned") item.append(o.riderSeenAt ? pair("seenByRider",localStamp(o.riderSeenAt)) :
            el("p",t("notSeen"),"note"));
        if (o.task==="failed") item.append(reattempt(o));
        if (o.riders.length) {
            const choice=select(item,"rider",[["",t("chooseRider")],...o.riders.map(id=>[id,t("rider")+" "+short(id)])]);
            const action=o.riderId?"reassign":"assign";
            const assign=button(action,()=>command(action,ref+" · "+t("rider")+" "+short(choice.value),
                orders+"/"+o.orderId+"/assign",{expectedVersion:o.version,riderId:choice.value}),o.task==="failed"?"light":"");
            assign.disabled=true;
            choice.onchange=()=>assign.disabled=!choice.value;
            item.append(group("actions",assign));
        } else if (o.assignable && !o.riderId) item.append(el("p",t("noRider"),"note"));
        else if (o.progress==="packed" && o.task==="assigned" && o.assignable===false)
            item.append(el("p",t("waitPickup"),"note"));
        else if (o.state==="received" && o.respondBy && o.progress!=="pending") item.append(followupButton());
        else if (!o.riderId) item.append(el("p",t("notReady"),"note good"));
    }
    for (const o of entries) {
        const link=el("button","","outline");
        link.dataset.select=o.orderId;
        link.append(group("row",el("strong","#"+short(o.orderId)),badge(boardStatus(o))),el("span",o.seller));
        link.onclick=()=>{
            selectOrder(o);
            if (matchMedia("(max-width:760px)").matches) focusHeading(detail.querySelector("h2"));
        };
        queue.append(link);
    }
    selectOrder(entries.find(o=>o.orderId===selectedOrder) || entries[0]);
}
function reattempt(o) {
    return group("actions",button("reattempt",()=>command("reattempt","#"+short(o.orderId),
        orders+"/"+o.orderId+"/reattempt",{expectedVersion:o.version})));
}
async function followup(box) {
    const cases=await pages(staff+"direct-followup","cases");
    for (const o of cases.sort((a,b)=>b.elapsedSeconds-a.elapsedSeconds)) {
        const item=card(box,o.orderId,o.kind);
        item.append(pair("rider",short(o.assignedRiderId)));
        if (o.recordedHolderId) item.append(pair("parcelHolder",short(o.recordedHolderId)));
        if (o.since) item.append(pair("since",localStamp(o.since)));
        if (o.reason) item.append(el("p",t(o.reason)));
        managerStep(item,o,o.kind==="failed_delivery" ? "checkAttempt" :
            o.kind==="estimate_passed" ? "checkHolder" : "checkPickup");
        reviewReport(item,o);
        if (o.kind==="failed_delivery") item.append(reattempt(o));
    }
    await vendorOrders(box,true);
}
async function riderTasks(box) {
    for (const summary of await pages(tasks,"orders")) {
        const o=await request(auth+"tasks/"+summary.orderId);
        const item=card(box,o.orderId,o.task), ref="#"+short(o.orderId), path=tasks+"/"+o.orderId+"/";
        const expectedVersion=o.version;
        if (o.task==="assigned") {
            if (o.seenAt) item.append(pair("seenByRider",localStamp(o.seenAt)));
            else if (o.assignmentVersion) item.append(button("markSeen",()=>command("markSeen",ref+" · "+t("seenHelp"),
                path+"seen",{expectedVersion,assignmentVersion:o.assignmentVersion}),"light"));
            if (o.pickupSellerId) {
                item.append(labelled("store",o.pickupShop),el("p",t(o.shopReleased?"shopReleased":"waitShop"),"note"));
                if (!o.shopReleased) {goods(item,o); continue;}
                const checklist=goods(item,o,true);
                checklist(button("pickup",()=>command("pickup",ref+" · "+o.pickupShop,path+"shop-pickup",
                    {expectedVersion,items:manifest(o),received:true})));
            } else {
                const from=o.fromRiderId?t("rider")+" "+short(o.fromRiderId):t("godown")+" "+short(o.pickupSite);
                item.append(el("p",from),group("actions",button("pickup",()=>command("pickup",ref+" · "+from,
                    path+"pickup",{expectedVersion,received:true,fromRiderId:o.fromRiderId}))));
            }
            continue;
        }
        if (o.task==="in_transit") {
            const stop=group("private",group("inline",icon("pin"),el("h2",o.address||o.locality)));
            for (const line of [o.landmark,o.contact]) if (line) stop.append(el("p",line));
            item.append(stop);
        }
        if (o.task==="failed") item.append(el("p",t("waitManager"),"note"));
        item.append(pair("due",money(o.outstandingPaise),"tone"));
        if (o.outstandingPaise>0) {
            const collection=o.task==="failed"?el("details"):item;
            if (collection!==item) {
                collection.append(el("summary",t("alreadyReceived")));
                item.append(collection);
            }
            const received=amount(collection,"cashIn",o.outstandingPaise);
            collection.append(group("actions",button("collect",()=>{
                const amountPaise=received();
                return command("collect",ref+" · "+money(amountPaise)+" · "+t("cashConfirm"),path+"collect",
                    {expectedVersion,amountPaise,collectionRef:crypto.randomUUID()});
            })));
        }
        if (o.task==="failed") continue;
        if (o.outstandingPaise===0) {
            const input=field(item,"proof","password");
            item.append(group("actions",button("deliver",()=>{
                if (!input.reportValidity()) return;
                return command("deliver",ref+" · "+t("deliverConfirm"),path+"deliver",
                    {expectedVersion,code:input.value,proofId:o.proofId},"POST",()=>{input.value="";});
            })));
        }
        const failure=el("details");
        failure.append(el("summary",t("issue")));
        const reason=select(failure,"reason",["customer_unavailable","customer_refused","payment_unavailable"].map(k=>[k,t(k)]));
        failure.append(group("actions",button("fail",()=>command("fail",ref+" · "+t(reason.value),path+"fail",
            {expectedVersion,reason:reason.value}),"danger")));
        item.append(failure);
    }
}
async function cash(box,manager) {
    const receipts=await pages((manager?orders:tasks)+"/cash","collections");
    receipts.sort((a,b)=>Number(!a.differencePaise)-Number(!b.differencePaise));
    for (const c of receipts) {
        const item=card(box,c.orderId,c.heldPaise?"heldCash":c.overagePaise?"overage":"closed");
        item.dataset.receipt=c.collectionRef;
        item.append(el("p",t("rider")+" "+short(c.riderId)+" · "+t("collectionRef")+" "+short(c.collectionRef),"minor"));
        item.append(pair("collected",money(c.collectedPaise)),pair("acknowledged",money(c.acknowledgedPaise)),
            pair(c.overagePaise?"overage":"withRider",money(c.overagePaise || c.heldPaise),
                c.overagePaise>0 || c.heldPaise>0?"tone warning":"tone"));
        if (manager && c.heldPaise>0) {
            const order=await request(orders+"/"+c.orderId);
            const received=amount(item,"actual",c.heldPaise);
            item.append(group("actions",button("handover",()=>{
                const actualPaise=received();
                return command("handover","#"+short(c.orderId)+" · "+money(actualPaise)+" · "+t("cashConfirm"),
                    orders+"/"+c.orderId+"/handover",{expectedVersion:order.version,actualPaise,
                    collectionRef:c.collectionRef,handoverRef:crypto.randomUUID()});
            })));
        }
        box.append(item);
    }
}
function cashBalance(box,values) {
    for (const [key,amount] of [["opening",values.openingPaise],["collected",values.collectedPaise],
            ["acknowledged",values.acknowledgedPaise],["netClose",values.closingPaise],
            ["withRider",values.heldPaise],["overage",values.overagePaise]]) {
        const row=pair(key,money(amount));
        row.dataset.balance=key;
        if (amount && ["withRider","overage"].includes(key)) row.classList.add("note");
        box.append(row);
    }
}
async function dailyCod(box) {
    const report=await request(staff+"delivery/daily-cod");
    const summary=el("article","","daily-summary");
    summary.append(el("h2",report.businessDate+" · "+report.timeZone),
        el("p",t("asOf")+" "+localStamp(report.asOf),"minor"));
    cashBalance(summary,report.totals);
    summary.append(el("p",t("cashScope"),"minor"));
    box.append(summary);
    for (const rider of report.riders) {
        const riderDiscrepancy=rider.heldPaise>0 || rider.overagePaise>0;
        const riderStatus=rider.heldPaise>0?"heldCash":rider.overagePaise>0?"overage":"closed";
        const section=el("details","","panel");
        section.append(el("summary",t("rider")+" "+short(rider.riderId)+" · "+t(riderStatus)+" · "
            +t("withRider")+" "+money(rider.heldPaise)+" · "+t("overage")+" "+money(rider.overagePaise),
            riderDiscrepancy?"warning":"neutral"));
        cashBalance(section,rider);
        box.append(section);
    }
    const context=el("article");
    context.append(el("h2",t("orderContext")),el("p",t("notSales"),"minor"),
        pair("billTotal",money(report.totals.billedPaise)),pair("due",money(report.totals.duePaise)));
    box.append(context);
    if (!report.orders.length) box.append(empty("empty"));
    for (const order of report.orders) {
        const item=card(box,order.orderId,order.task || order.state);
        item.append(pair("billTotal",money(order.billedPaise)),pair("due",money(order.duePaise)));
        if (!order.collections.length) item.append(el("p",t("noCollection"),"minor"));
        for (const entry of order.collections) {
            const entryStatus=entry.heldPaise>0?"heldCash":entry.overagePaise>0?"overage":"closed";
            const details=el("details");
            details.append(el("summary",t("rider")+" "+short(entry.riderId)+" · "+t("collectionRef")+" "+short(entry.collectionRef)
                    +" · "+t(entryStatus),entry.differencePaise?"warning":"neutral"),
                el("small",entry.collectionRef),pair("collected",money(entry.collectedPaise)),
                el("small",localStamp(entry.collectedAt)));
            if (!entry.receipts.length) details.append(el("p",t("noReceipt"),"note"));
            for (const receipt of entry.receipts) {
                details.append(pair("acknowledged",money(receipt.actualPaise)),
                    el("small",localStamp(receipt.receivedAt)+" · "+receipt.handoverRef));
            }
            item.append(group("stack",details,pair(entry.overagePaise?"overage":"withRider",
                money(entry.overagePaise || entry.heldPaise),entry.differencePaise?"note":"minor")));
        }
        item.append(el("small","#"+order.orderId+" · "+t("site")+" "+short(order.siteId)));
    }
}
const sections = {
    vendor:{requests:vendorOrders,inventory},
    manager:{board:managerBoard,exceptions:box=>vendorOrders(box,true),followup,managerCash:box=>cash(box,true),dailyCod},
    rider:{tasks:riderTasks,riderCash:box=>cash(box,false)}
};
async function load() {
    const generation=++epoch;
    clearTimeout(refreshTimer);
    view.replaceChildren();
    const pagesForUser=Object.assign({},...session.roles.map(role=>sections[role]),{security});
    if (!Object.hasOwn(pagesForUser,tab)) tab=Object.keys(pagesForUser)[0];
    $("identity").replaceChildren(el("span",session.roles.map(t).join(" / ")||t("account"),"kicker"),
        el("small",short(session.principalId)));
    $("exit").replaceChildren(button("logout",()=>logout(),"quiet"));
    const nav=el("nav");
    for (const key of Object.keys(pagesForUser)) {
        const link=button(key,async()=>{tab=key;await load();},tab===key?"current":"");
        link.setAttribute("aria-pressed",String(tab===key));nav.append(link);
    }
    const list=el("section");
    list.id="list";
    const panel=group("workspace",group("row",el("h1",t(tab)),button("refresh",liveQueue()?start:load,"quiet")));
    view.append(group("workspace-grid",nav,panel));
    await pagesForUser[tab](list);
    if (generation!==epoch) return;
    if (!list.childElementCount) list.append(empty(tab==="tasks"?"noTasks":"empty",sectionsIcons[tab]));
    if (liveQueue()) {
        const actions=attentionCount(list);
        const summary=group("row",el("strong",t("attention")+" · "+actions),
            el("small",t("checkedAt")+" "+time(Date.now())));
        summary.setAttribute("aria-live","polite");
        panel.append(summary);
        list.addEventListener("input",()=>list.dataset.editing="true");
        refreshTimer=setTimeout(()=>refreshQueue(list,generation),60000);
    }
    panel.append(list);
    if (!passiveRead) focusAfter=panel.querySelector("h1");
}
function attentionCount(list) {
    return list.querySelectorAll("article[data-attention],article:has([data-action])").length;
}
function refreshQueue(list,generation) {
    if (generation!==epoch || !session || retry || document.hidden) return;
    // Never replace a checklist, cash amount or proof while someone is entering it.
    if (busy || dialog.open || list.dataset.editing || list.contains(document.activeElement) ||
            list.querySelector("details[open],input:checked,input[name=minutes]:valid")) {
        expireStops(list,generation);
        return;
    }
    for (const stop of list.querySelectorAll(".private")) stop.remove();
    revalidate();
}
function expireStops(list,generation) {
    if (generation!==epoch) return;
    // Hide private destinations on schedule without destroying active inputs or checklists.
    for (const stop of list.querySelectorAll(".private")) stop.remove();
    list.prepend(group("note row",el("span",t(tab==="tasks"?"refreshTask":"refreshWork")),button("refresh",start,"light")));
}
$("language").onchange = () => {
    lang=$("language").value;
    document.documentElement.lang=lang;
    if (session) run(load); else signIn(loginMode);
};
function invalidateQueue() {
    if (!session || tab==="security") return;
    epoch++;
    clearTimeout(refreshTimer);
    if (dialog.open) dialog.close();
    $("confirm-info").textContent="";
    $("identity").replaceChildren();
    if (retry) {
        retry.invalidated=true;
        if (retry.assignment) retry.info="";
    }
    view.replaceChildren(button("refresh",start));
    if (!document.hidden) status(t("network"),true);
}
function revalidate() {
    if (!session || tab==="security" || document.hidden) return;
    refreshQueued=busy;
    if (!busy) run(start,true);
}
document.addEventListener("visibilitychange",()=>{
    if (document.hidden) invalidateQueue();
    else revalidate();
});
window.addEventListener("offline",invalidateQueue);
window.addEventListener("online",revalidate);
window.addEventListener("pagehide",forget);
window.addEventListener("pageshow",event=>{if(event.persisted) run(start);});
run(start);

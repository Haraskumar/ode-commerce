"use strict";
const $ = id => document.getElementById(id);
const view = $("view"), notice = $("message"), dialog = $("confirmation");
const auth = "/v1/workforce/", staff = "/v1/staff/", vendor = "/v1/vendor/";
const tasks = staff+"delivery/tasks", orders = staff+"delivery/orders";
let lang = "en", session, tab, busy = false, retry, idleTimer, refreshTimer, epoch = 0;
const t = key => words[key]?.[lang==="gu" ? 1 : lang==="hi" ? 2 : 0] || key;
const money = paise => new Intl.NumberFormat(lang+"-IN",{style:"currency",currency:"INR"}).format(paise/100);
const time = value => new Date(value).toLocaleTimeString(lang+"-IN",{timeZone:"Asia/Kolkata",hour:"numeric",minute:"2-digit"});
const short = id => id.slice(-8).toUpperCase();
function el(tag, text="", cls="") {
    const node = document.createElement(tag);
    node.textContent = text;
    if (cls) node.className = cls;
    return node;
}
function group(cls,...children) {
    const node = el("div","",cls);
    node.append(...children);
    return node;
}
function status(message="",error=false) {
    notice.className = error ? "error" : "";
    notice.textContent = message;
}
function button(id,fn,cls="") {
    const node = el("button",t(id),cls);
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
function confirmAction(action,info) {
    $("confirm-title").textContent = t(action);
    $("confirm-info").textContent = info;
    $("cancel").textContent = t("cancel");
    $("confirm").textContent = t("confirm");
    dialog.returnValue = "";
    return new Promise(resolve => {
        dialog.onclose = () => resolve(dialog.returnValue==="ok");
        dialog.showModal();
    });
}
async function request(path,data,method="POST",key) {
    const options = {credentials:"same-origin",mode:"same-origin",cache:"no-store",signal:AbortSignal.timeout(16000)};
    if (data!==undefined) {
        const token = (await request(auth+"csrf")).csrfToken;
        options.method = method;
        options.headers = {"Content-Type":"application/json","X-CSRFToken":token};
        if (key) options.headers["Idempotency-Key"] = key;
        options.body = JSON.stringify(data);
    }
    const response = await fetch(path,options);
    const result = await response.json();
    if (!response.ok) throw Object.assign(new Error(),{status:response.status,reason:result.error,onHold:result.onHold});
    return result;
}
function forget() {
    epoch++;
    session = tab = retry = null;
    clearTimeout(idleTimer);
    clearTimeout(refreshTimer);
    if (dialog.open) dialog.close();
    view.replaceChildren();
    status();
}
function armTimeout() {
    clearTimeout(idleTimer);
    idleTimer = setTimeout(() => {forget(); signIn(); status(t("expired"),true);},session.idleSeconds*1000);
}
async function run(fn) {
    if (busy) return;
    busy = true;
    const before = epoch;
    view.inert = true;
    $("language").disabled = true;
    status(t("working"));
    try {
        await fn();
        if (session) armTimeout();
        if (notice.textContent===t("working")) status();
    } catch (err) {
        if (err.status===401 && session && (tab!=="security" ||
                !await request(auth+"session").then(s=>s.principalId===session.principalId).catch(()=>false))) {
            forget(); signIn(); status(t("expired"),true);
        } else if (retry && (!err.status || err.status>=500)) {
            status(t("uncertain"),true);
            view.replaceChildren(group("actions",button("retry",retry),button("check",async()=>{
                retry=null; await load();
            },"light")));
        } else {
            retry = null;
            const message = err.onHold ? "held" : err.reason==="invalid_password" ? "weak" :
                err.status===401 ? "invalid" : err.status===429 ? "limit" : err.status===403 ? "denied" :
                err.status===409 || err.status===404 ? "stale" : err.status===400 ? "checkFields" :
                err.reason==="factor_unavailable" ? "keyError" : err.message || "network";
            if (session && [403,404,409].includes(err.status)) {
                try { await load(); } catch { view.replaceChildren(button("refresh",load)); }
            }
            status(t(words[message] ? message : "network"),true);
        }
    } finally {
        busy = false; view.inert = false;
        // Language changes rebuild the screen. Do not discard a one-time setup key or pending retry.
        $("language").disabled = Boolean(view.querySelector("output") || retry);
        if (before!==epoch && !session && !view.childElementCount) signIn();
    }
}
function signIn(mode="login",setup=null) {
    clearTimeout(refreshTimer);
    const form = el("form","","card");
    form.autocomplete="off";
    form.append(el("p",t("brand"),"kicker"),el("h1",t(mode)));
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
            if (result.confirmationRequired) {
                signIn(mode==="activate"?"confirm":"confirm-migration",result);
                return;
            }
            view.replaceChildren();
            await start();
        });
    };
    view.replaceChildren(form);
}
async function logout(all=false) {
    await request(auth+(all?"logout-all":"logout"),{});
    forget(); signIn();
}
async function start() {
    try { session = await request(auth+"session"); }
    catch (err) {
        if (err.status!==401) throw err;
        forget(); signIn(); return;
    }
    tab = null;
    await load();
}
function security(box) {
    box.append(el("p",t("securityHelp")));
    const password = field(box,"password","password"), code = field(box,"code","password");
    const change = async (op,extra={}) => {
        const data = {password:password.value,code:code.value,...extra};
        password.value=code.value="";
        const result = await request(auth+op,data);
        if (!result.setupKey) {forget();signIn();return;}
        signIn("confirm-replacement",result);
    };
    box.append(group("actions",button("replace-factor",()=>change("replace-factor"))));
    const next = field(box,"newPassword","password");
    box.append(group("actions",button("change-password",async()=>{
        if (await confirmAction("change-password",t("revokeAll"))) {
            const newPassword=next.value; next.value=""; await change("change-password",{newPassword});
        }
    },"light"),button("logout-all",()=>logout(true),"danger")));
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
async function command(action,info,path,body,method="POST") {
    if (!await confirmAction(action,info)) return;
    const key = crypto.randomUUID(), principal = session.principalId;
    retry = async()=>{
        if ((await request(auth+"session")).principalId!==principal) throw Object.assign(new Error(),{status:401});
        await request(path,body,method,key);
        retry=null;
        await load();
        status(t("recorded"));
    };
    await retry();
}
function card(box,id,state) {
    const item = el("article");
    item.dataset.order=id;
    item.append(group("row",el("h2","#"+short(id)),el("span",t(state),"tag")));
    box.append(item);
    return item;
}
const lines = item => item.items || [item];
const manifest = item => lines(item).map(({offerId,quantity})=>({offerId,quantity}));
function goods(box,item,check=false) {
    const list=el("ul"), checks=[];
    for (const line of lines(item)) {
        const row=el("li"), label = el(check?"label":"div",line.quantity+" × "+line.name+" · "+line.pack,check?"check":"");
        if (check) {
            const tick=el("input");tick.type="checkbox";label.prepend(tick);checks.push(tick);
        }
        row.append(label); list.append(row);
    }
    box.append(list);
    return () => { if (checks.some(c=>!c.checked)) throw new Error("verifyItems"); };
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
        const item=el("article");
        item.dataset.offer=o.offerId;
        item.append(el("p",o.seller,"kicker"),el("h2",o.name+" · "+o.pack),el("p",money(o.unitPaise)));
        const input=field(item,"units","number",o.indicativeQuantity??"");
        item.append(group("actions",button("report",()=>{
            const units=quantity(input);
            return command("report",o.name+" · "+units,vendor+"offers/"+o.offerId+"/availability",
                {expectedVersion:o.version,indicativeQuantity:units},"PUT");
        })));
        box.append(item);
    }
}
async function vendorOrders(box,exceptions=false) {
    for (const o of await pages(exceptions?staff+"partner-exceptions":vendor+"requests","requests")) {
        const item=card(box,o.orderId,o.partnerState), path=vendor+"requests/"+o.orderId+"/";
        const ref="#"+short(o.orderId), version={expectedVersion:o.version};
        item.append(el("p",o.seller,"minor"));
        if (o.readyEstimate) item.append(el("p",t("readyAt")+" "+time(o.readyEstimate)));
        if (o.holdDetail) item.append(el("p",t(o.holdDetail)));
        const verify=goods(item,o,!exceptions && ["accepted","ready"].includes(o.partnerState));
        if (exceptions) continue;
        if (o.partnerState==="pending") {
            item.append(el("p",t("replyBy")+" "+time(o.respondBy)));
            const prep=field(item,"minutes","number");
            prep.min="1";
            item.append(group("actions",button("accept",()=>{
                const prepMinutes=quantity(prep);
                return command("accept",ref+" · "+prepMinutes+" "+t("minutes"),path+"accept",{...version,prepMinutes});
            }),button("decline",()=>command("decline",ref,path+"decline",version),"danger")));
        } else if (o.partnerState==="accepted") {
            item.append(group("actions",button("pack",()=>{
                verify();
                return command("pack",ref+" · "+t("packConfirm"),path+"ready",{...version,items:manifest(o),packedAndChecked:true});
            })));
        } else if (o.partnerState==="ready") {
            let collection;
            try {collection=await request(path+"collection");}
            catch(err) {if (err.status!==409) throw err;}
            if (!collection) {item.append(el("p",t("waitRider")));continue;}
            const riderId=collection.riderId;
            item.append(el("p",t("rider")+" · "+short(riderId)));
            if (collection.handedOver) item.append(el("p",t("waitPickup")));
            else item.append(group("actions",button("release",()=>{
                verify();
                return command("release",ref+" · "+t("rider")+" "+short(riderId),path+"collection",
                    {expectedVersion:collection.version,riderId,items:manifest(o),handedOver:true});
            })));
        }
    }
}
async function managerBoard(box) {
    for (const o of await pages(auth+"board","orders")) {
        const item=card(box,o.orderId,o.task || o.progress), ref="#"+short(o.orderId);
        item.append(el("p",o.seller+" · "+t(o.progress)));
        if (o.readyEstimate) item.append(el("p",t("readyAt")+" "+time(o.readyEstimate),"minor"));
        if (o.riderId) item.append(el("p",t("rider")+" "+short(o.riderId)));
        if (o.task==="failed") item.append(reattempt(o));
        if (o.riders.length) {
            const choice=select(item,"rider",o.riders.map(id=>[id,t("rider")+" "+short(id)]));
            item.append(group("actions",button("assign",()=>command("assign",ref+" · "+t("rider")+" "+short(choice.value),
                orders+"/"+o.orderId+"/assign",{expectedVersion:o.version,riderId:choice.value}))));
        } else if (o.assignable && !o.riderId) item.append(el("p",t("noRider")));
    }
}
function reattempt(o) {
    return group("actions",button("reattempt",()=>command("reattempt","#"+short(o.orderId),
        orders+"/"+o.orderId+"/reattempt",{expectedVersion:o.version})));
}
async function followup(box) {
    for (const o of await pages(staff+"direct-followup","cases")) {
        const item=card(box,o.orderId,o.kind);
        item.append(el("p",t("rider")+" "+short(o.assignedRiderId)+" · "+time(o.since)));
        if (o.reason) item.append(el("p",t(o.reason)));
        if (o.kind==="failed_delivery") item.append(reattempt(o));
    }
}
async function riderTasks(box) {
    for (const summary of await pages(tasks,"orders")) {
        const o=await request(auth+"tasks/"+summary.orderId);
        const item=card(box,o.orderId,o.task), ref="#"+short(o.orderId), path=tasks+"/"+o.orderId+"/";
        const expectedVersion=o.version;
        if (o.task==="assigned") {
            if (o.pickupSellerId) {
                item.append(el("p",o.pickupShop),el("p",t("matchQuantity"),"minor"));
                const verify=goods(item,o,true);
                item.append(group("actions",button("pickup",()=>{
                    verify();
                    return command("pickup",ref+" · "+o.pickupShop,path+"shop-pickup",
                        {expectedVersion,items:manifest(o),received:true});
                })));
            } else {
                const from=o.fromRiderId?t("rider")+" "+short(o.fromRiderId):t("godown")+" "+short(o.pickupSite);
                item.append(el("p",from),group("actions",button("pickup",()=>command("pickup",ref+" · "+from,
                    path+"pickup",{expectedVersion,received:true,fromRiderId:o.fromRiderId}))));
            }
            continue;
        }
        if (o.task==="in_transit") {
            const stop=group("private",el("h2",o.address||o.locality));
            for (const line of [o.landmark,o.contact]) if (line) stop.append(el("p",line));
            item.append(stop);
        }
        item.append(el("p",t("due")+" · "+money(o.outstandingPaise)));
        if (o.outstandingPaise>0) {
            const received=amount(item,"cashIn",o.outstandingPaise);
            item.append(group("actions",button("collect",()=>{
                const amountPaise=received();
                return command("collect",ref+" · "+money(amountPaise)+" · "+t("cashConfirm"),path+"collect",
                    {expectedVersion,amountPaise,collectionRef:crypto.randomUUID()});
            })));
        }
        if (o.task==="failed") {item.append(el("p",t("waitManager")));continue;}
        if (o.outstandingPaise===0) {
            const input=field(item,"proof","password");
            item.append(group("actions",button("deliver",()=>{
                if (!input.reportValidity()) return;
                const code=input.value; input.value="";
                return command("deliver",ref+" · "+t("deliverConfirm"),path+"deliver",{expectedVersion,code,proofId:o.proofId});
            })));
        }
        const reason=select(item,"reason",["customer_unavailable","customer_refused","payment_unavailable"].map(k=>[k,t(k)]));
        item.append(group("actions",button("fail",()=>command("fail",ref+" · "+t(reason.value),path+"fail",
            {expectedVersion,reason:reason.value}),"danger")));
    }
}
async function cash(box,manager) {
    for (const c of await pages((manager?orders:tasks)+"/cash","collections")) {
        const item=card(box,c.orderId,c.heldPaise?"heldCash":c.overagePaise?"overage":"closed");
        item.dataset.receipt=c.collectionRef;
        item.append(el("p",t("rider")+" "+short(c.riderId)+" · "+t("receipt")+" "+short(c.collectionRef),"minor"));
        for (const [label,val] of [["collected",c.collectedPaise],["received",c.acknowledgedPaise],["difference",c.differencePaise]]) {
            item.append(group("row",el("p",t(label)),el("strong",money(val))));
        }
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
const sections = {
    vendor:{requests:vendorOrders,inventory},
    manager:{board:managerBoard,exceptions:box=>vendorOrders(box,true),followup,managerCash:box=>cash(box,true)},
    rider:{tasks:riderTasks,riderCash:box=>cash(box,false)}
};
async function load() {
    const generation=++epoch;
    clearTimeout(refreshTimer);
    view.replaceChildren();
    const pagesForUser=Object.assign({},...session.roles.map(role=>sections[role]),{security});
    if (!Object.hasOwn(pagesForUser,tab)) tab=Object.keys(pagesForUser)[0];
    const heading=group("row",el("p",(session.roles.map(t).join(" / ")||t("account"))+" · "+short(session.principalId),"kicker"),
        button("logout",()=>logout(),"light"));
    const nav=el("nav");
    for (const key of Object.keys(pagesForUser)) {
        const link=button(key,async()=>{tab=key;await load();},tab===key?"current":"");
        link.setAttribute("aria-pressed",String(tab===key));nav.append(link);
    }
    const list=el("section");
    list.id="list";
    view.append(heading,nav,group("row",el("h1",t(tab)),button("refresh",load,"light")));
    await pagesForUser[tab](list);
    if (generation!==epoch) return;
    if (!list.childElementCount) list.append(el("p",t("empty"),"empty"));
    view.append(list);
    // Never leave a private delivery stop on an abandoned or reassigned screen.
    if (tab==="tasks") refreshTimer=setTimeout(()=>{
        if (!busy && generation===epoch) {
            list.replaceChildren(el("p",t("refreshTask"),"empty"));
        }
    },60000);
}
$("language").onchange = () => {
    lang=$("language").value;
    document.documentElement.lang=lang;
    if (session) run(load); else signIn();
};
document.addEventListener("visibilitychange",()=>{
    if (document.hidden && session && view.querySelector("#list")) {
        epoch++;
        if (dialog.open) dialog.close();
        view.querySelector("#list").replaceChildren();
    } else if (!document.hidden && session && !busy && !retry && !view.querySelector("#list")?.childElementCount
               && !view.querySelector("form")) run(start);
});
window.addEventListener("pagehide",forget);
window.addEventListener("pageshow",event=>{if(event.persisted) run(start);});
run(start);

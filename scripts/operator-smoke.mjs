// Real Chromium, fresh profile, loopback DevTools only. Do not collect network
// traces or dump the DOM: either could disclose the fictional code/credentials.
import {spawn} from "node:child_process";
import {existsSync, readFileSync, mkdtempSync, writeFileSync} from "node:fs";
import {join, resolve} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {once} from "node:events";

import {createInterface} from "node:readline";
const [folder,pin] = process.argv.slice(2);
// Standard output is a private pipe to the local PyOTP adapter. Never trace page content.
const input = createInterface({input:process.stdin});
const lines = input[Symbol.asyncIterator]();
const receive = async () => JSON.parse((await lines.next()).value);
const transmit = value => process.stdout.write(JSON.stringify(value)+"\n");
const {users,offers,groceries} = await receive();
const screenshots=mkdtempSync(resolve(".tmp","ui-review-"));
console.error("Local screenshot folder",screenshots);
const profile = resolve(folder,"operator-profile");
const binary = [join(process.env.ProgramFiles, "Google/Chrome/Application/chrome.exe"),
    join(process.env["ProgramFiles(x86)"], "Microsoft/Edge/Application/msedge.exe")].find(existsSync);
if (!binary) throw Error("Install Chrome or Edge for the optional real-browser smoke test.");
const browser = spawn(binary, ["--headless=new", "--no-first-run", "--disable-sync", "--disable-extensions",
    "--disable-background-networking", "--disable-component-update", "--remote-debugging-port=0",
    "--remote-debugging-address=127.0.0.1", "--user-data-dir=" + profile,
    "--ignore-certificate-errors-spki-list=" + pin, "about:blank"], {stdio:"ignore", windowsHide:true});
const stopped = once(browser, "exit");
let socket;
let seq = 0;
const waiters = new Map();

async function waitFor(read, description) {
    const until = Date.now() + 15000;
    while (Date.now() < until) {
        const result = await read();
        if (result) return result;
        await delay(75);
    }
    throw Error("Timed out: " + description);
}

function send(method, params={}, sessionId) {
    const id = ++seq;
    return new Promise((accept,reject) => {
        waiters.set(id,{accept,reject});
        socket.send(JSON.stringify({id,method,params,sessionId}));
    });
}

try {
    const file = join(profile, "DevToolsActivePort");
    const port = await waitFor(() => existsSync(file) && readFileSync(file,"utf8").trim().split("\n")[0], "browser startup");
    const version = await (await fetch("http://127.0.0.1:" + port + "/json/version")).json();
    console.error("Real browser:", version.Browser);
    socket = new WebSocket(version.webSocketDebuggerUrl);
    await new Promise((ok,fail) => { socket.onopen=ok; socket.onerror=fail; });
    socket.onmessage = event => {
        const message = JSON.parse(event.data);
        const waiter = waiters.get(message.id);
        if (!waiter) return;
        waiters.delete(message.id);
        if (message.error) waiter.reject(Error("Browser command failed"));
        else waiter.accept(message.result);
    };
    const literal = JSON.stringify;
    const workforce = "https://127.0.0.1:" + Number(process.env.ODE_DEMO_PORT) + "/";
    async function open(url,width,offline=false) {
        const {browserContextId} = await send("Target.createBrowserContext");
        const {targetId} = await send("Target.createTarget",{url:"about:blank",browserContextId});
        const {sessionId} = await send("Target.attachToTarget",{targetId,flatten:true});
        const evaluate = async expression => {
            const r=await send("Runtime.evaluate",{expression,returnByValue:true,awaitPromise:true},sessionId);
            if (r.exceptionDetails) throw Error("Browser action failed");
            return r.result.value;
        };
        async function resize(px) {
            await send("Emulation.setDeviceMetricsOverride",{width:px,height:844,deviceScaleFactor:1,mobile:px<800},sessionId);
        }
        await resize(width);
        if (offline) {
            await send("Page.enable",{},sessionId);
            await send("Page.addScriptToEvaluateOnNewDocument",{source:`(() => {
                const original=window.fetch;
                window.fetch=(...args)=>{
                    if (args[0]!=="/v1/workforce/session") return original(...args);
                    window.fetch=original;
                    return Promise.resolve(Response.json({error:"offline"},{status:503}));
                };
            })()`},sessionId);
        }
        const navigation=await send("Page.navigate",{url},sessionId);
        if (navigation.errorText) throw Error(navigation.errorText);
        const ready=async()=>{
            await waitFor(()=>evaluate("document.querySelector('main') && !document.querySelector('main').inert && !document.querySelector('#view')?.inert"),"interface ready");
            if (await evaluate("!!document.querySelector('#message.error')")) throw Error("Operator action rejected");
        };
        const selector = css => "document.querySelector("+literal(css)+")";
        const visible = async css => waitFor(()=>evaluate("!!"+selector(css)+"?.offsetWidth"),css);
        const click = async css => {
            await visible(css);
            if (!await evaluate("(()=>{const b="+selector(css)+";if(!b.offsetWidth || b.disabled || b.closest('[inert]')) return false; b.scrollIntoView({block:'center'}); b.click();return true;})()"))
                throw Error("Inactive control: "+css);
        };
        const fill = async (css,value) => {
            await visible(css);
            await evaluate("(()=>{const field="+selector(css)+";field.value="+literal(value)+
                ";field.dispatchEvent(new Event('input',{bubbles:true}));})()");
        };
        const act = async (id,confirm=false,scope="") => {
            await ready();
            await click(scope+' [data-action="'+id+'"]');
            if (confirm) await click("dialog[open] #confirm");
            await ready();
        };
        const focus = async () => {
            await send("Page.bringToFront",{},sessionId);
            await ready();
        };
        const layout=async()=>{
            const result=await evaluate(`(()=>{
                if(document.documentElement.scrollWidth>innerWidth) return "page overflow";
                for(const node of document.querySelectorAll("button, input:not([type=checkbox]), select, summary, label.check")) {
                    if(!node.offsetWidth) continue;
                    if(node.offsetHeight<44 || node.offsetWidth<44) return "small target "+node.tagName+" "+node.id;
                    if(node.matches("input,select") && parseFloat(getComputedStyle(node).fontSize)<16) return "small input";
                    if(node.getBoundingClientRect().right>innerWidth+1) return "control overflow "+node.id;
                }
                return "";
            })()`);
            if (result) throw Error(result);
        };
        async function locale(value) {
            await fill("#language",value);
            await evaluate("document.querySelector('#language').dispatchEvent(new Event('change'));true");
            await ready();
        }
        async function shot(name) {
            // Never capture enrolment, login credentials, mailbox or delivery codes.
            if (!await evaluate(`![...document.querySelectorAll("input[type=password],#code,output")].some(n=>n.value||n.textContent)`))
                throw Error("Private value on screen");
            await evaluate("window.scrollTo(0,0);true");
            await layout();
            const {width,height,lang}=await evaluate(`({width:innerWidth,
                height:document.querySelector('dialog[open]') || document.querySelector('#bar')?.offsetHeight
                    ? innerHeight : document.documentElement.scrollHeight,
                lang:document.documentElement.lang})`);
            const result=await send("Page.captureScreenshot",{format:"png",captureBeyondViewport:true,
                clip:{x:0,y:0,width,height,scale:1}},sessionId);
            writeFileSync(join(screenshots,name+"-"+lang+"-"+width+".png"),Buffer.from(result.data,"base64"));
        }
        async function matrix(name,desktop=false) {
            for (const language of ["gu","hi","en"]) {
                await locale(language);
                for (const px of [320,360,390,412,768,1280]) {
                    await resize(px);
                    await layout();
                    if (px===({gu:360,hi:390,en:desktop?1280:390})[language]) await shot(name);
                }
            }
            await resize(width);
        }
        const keyboard=async()=>{
            await send("Input.dispatchKeyEvent",{type:"keyDown",key:"Tab",code:"Tab",windowsVirtualKeyCode:9},sessionId);
            await send("Input.dispatchKeyEvent",{type:"keyUp",key:"Tab",code:"Tab",windowsVirtualKeyCode:9},sessionId);
            if (!await evaluate("document.activeElement.matches(':focus-visible') && getComputedStyle(document.activeElement).outlineStyle!=='none'"))
                throw Error("Keyboard focus missing");
        };
        if (offline) {
            await visible('#view button');
            if (!await evaluate('!!view.querySelector("[data-action=refresh]")'))
                throw Error("First session failure did not render a retry action");
            if (!await evaluate('notice.textContent===t("network") && !view.querySelector(".private")'))
                throw Error("Offline retry missing or stale private data");
            await click('#view [data-action="refresh"]');
        }
        await visible(url===workforce?'[data-action="activate"]':'#send:not(:disabled)');
        await ready();
        const reload=async css=>{
            await evaluate("window.beforeReload=true");
            await send("Page.reload",{},sessionId);
            await waitFor(()=>evaluate('!window.beforeReload && !!document.querySelector("nav")'),"portal reload");
            await visible(css);
            await ready();
        };
        return {evaluate,click,fill,act,visible,ready,focus,layout,shot,matrix,locale,resize,keyboard,reload};
    }
    const operators = {};
    for (const login of Object.keys(users)) {
        const page=operators[login]=await open(workforce,login==="rider"?360:390,login==="manager");
        const {fill,act,evaluate,layout}=page;
        await layout();
        if (login==="shop-a") {
            await page.shot("staff-sign-in");
            await page.keyboard();
            await act("migrate-factor");
            await page.shot("staff-migration");
        }
        await act("activate");
        if (login==="shop-a") await page.shot("staff-activation");
        await fill("[name=loginName]",login);
        await fill("[name=invitation]",users[login].invitation);
        await fill("[name=password]",users[login].password);
        await act("activate");
        transmit({login,setup:await evaluate("document.querySelector('output').textContent")});
        await fill("[name=code]",await receive());
        await act("confirm");
        await act("logout");
        await fill("[name=loginName]",login);
        await fill("[name=password]",users[login].password);
        transmit({login});
        await fill("[name=code]",await receive());
        await act("login");
        await page.visible("nav");
        await layout();
        for (const locale of ["gu","hi","en"]) {
            await fill("#language",locale);
            await evaluate("document.querySelector('#language').dispatchEvent(new Event('change')); true");
            await page.ready();
            await layout();
            if (!await evaluate("document.documentElement.lang==="+literal(locale))) throw Error("Language change failed");
        }
        if (!await evaluate("!localStorage.length && !sessionStorage.length && !document.cookie.includes('ode_workforce')"))
            throw Error("Unexpected browser storage");
        if (login.startsWith("shop")) {
            await act("inventory");
            const stock=login==="shop-a"?[[offers[0],1],[groceries[0],2],[groceries[1],1]]:[[offers[1],1]];
            if (!await evaluate("document.querySelectorAll('[data-offer]').length==="+stock.length))
                throw Error("Unexpected shop stock scope");
            for (const [id,units] of stock) {
                const scope='[data-offer="'+id+'"]';
                await fill(scope+" [name=units]",String(units));
                await evaluate("performance.clearResourceTimings()");
                await act("report",true,scope);
                if (await evaluate('performance.getEntriesByType("resource").some(r=>r.name.endsWith("/workforce/csrf") || r.name.endsWith("/workforce/session"))'))
                    throw Error("Redundant credential reads on first send");
            }
            if (login==="shop-a") await page.matrix("vendor-stock");
        } else if (login==="manager") {
            if (!await evaluate(`[{progress:"pending"},{progress:"accepted"},{progress:"packed"},
                {progress:"late",readyEstimate:"invalid"},{progress:"failed",readyEstimate:"2026-01-01"}]
                .sort(compareOrders).map(o=>o.progress).join()==="failed,late,packed,accepted,pending"`))
                throw Error("Unexpected queue priority");
            await act("security");
            await page.shot("staff-security");
            if (!await evaluate(`(() => {
                const original=window.fetch;
                let requests=0;
                window.fetch=()=>{requests++; throw Error("Unexpected submission");};
                try {
                    const change=document.querySelector('[data-action=change-password]');
                    const replace=document.querySelector('[data-action=replace-factor]');
                    change.click(); replace.click();
                    const fields=change.form.elements;
                    fields.password.value=crypto.randomUUID();
                    fields.code.value="123";
                    fields.newPassword.value=fields.confirmPassword.value=crypto.randomUUID();
                    change.click();
                    fields.code.value="123456";
                    for (const invalid of ["short","1".repeat(16)," ".repeat(16),fields.password.value]) {
                        fields.newPassword.value=fields.confirmPassword.value=invalid;
                        change.click();
                    }
                    fields.newPassword.value=crypto.randomUUID();
                    change.click();
                    return !requests && !dialog.open && !busy && notice.textContent===t("mismatch");
                } finally { window.fetch=original; }
            })()`))
                throw Error("Security validation did not block invalid submissions locally");
            await evaluate("status()");
            await act("exceptions");
            await page.shot("manager-exceptions");
        } else {
            await page.shot("rider-empty");
        }
        console.error("PASS separate activation, MFA, login and narrow viewport:",login);
    }
    const {manager,rider}=operators;
    async function verifyClose(collected,received,held,orderCount) {
        await manager.act("dailyCod");
        await manager.act("refresh");
        const expected=["₹0","₹"+collected,"₹"+received,"₹"+held,"₹"+held,"₹0"];
        if (!await manager.evaluate(`(()=>{
            const amounts=[...view.querySelectorAll(".daily-summary [data-balance] strong")].map(n=>n.textContent);
            return JSON.stringify(amounts)===JSON.stringify(${literal(expected)}) &&
                view.querySelectorAll("[data-order]").length===${orderCount} &&
                !view.querySelector("#list input,#list button,.private") &&
                view.querySelector(".daily-summary").textContent.includes("Asia/Kolkata");
        })()`)) throw Error("Daily cash summary or trace mismatch");
    }
    async function reconnect(portal,selector) {
        await portal.evaluate('window.dispatchEvent(new Event("offline"))');
        if (await portal.evaluate('!!view.querySelector("[data-order],.private")'))
            throw Error("Stale work remained after disconnect");
        await portal.evaluate('window.dispatchEvent(new Event("online"))');
        await portal.visible(selector);
        await portal.ready();
        if (!await portal.evaluate('view.textContent.includes(t("checkedAt")) && view.textContent.includes(t("attention"))'))
            throw Error("Missing queue freshness and work count");
    }
    async function checklist(page,card,action,count) {
        const inputs=card+' input[type=checkbox]';
        if (!await page.evaluate("document.querySelectorAll("+literal(inputs)+").length==="+count))
            throw Error("Missing manifest items");
        for (let i=0;i<count;i++) {
            if (!await page.evaluate("document.querySelector("+literal(card+' [data-action="'+action+'"]')+").disabled"))
                throw Error("Action enabled before all item checks");
            await page.click(inputs+":not(:checked)");
        }
        await page.act(action,true,card);
    }
    for (const [index,login] of ["shop-a","shop-b","shop-a"].entries()) {
        const multi=index===2;
        const shop=operators[login];
        const buyer=await open("https://localhost:" + Number(process.env.ODE_DEMO_CUSTOMER_PORT) + "/",390);
        const verifyBill=async selector=>{
            if (!await buyer.evaluate(`(() => {
                const box=document.querySelector(${literal(selector)});
                const amounts=[...box.querySelectorAll(".line .price")].map(n=>n.textContent).sort();
                const totals=[...box.querySelectorAll(".pair strong")].map(n=>n.textContent);
                return amounts.join()==="₹30,₹80" && ["₹110","₹10","₹120"].every(s=>totals.includes(s))
                    && money(9950)==="₹99.50" && money(1000050)==="₹10,000.50";
            })()`)) throw Error("Incorrect two-line COD breakdown");
        };
        const customer = async (id,step) => {
            await buyer.click("#"+id);
            await waitFor(()=>buyer.evaluate("document.querySelector('#status').dataset.step==="+literal(step)),step);
            await buyer.ready();
        };
        if (!index) {
            await buyer.matrix("customer-verification");
            await buyer.keyboard();
        }
        await customer("send","sent");
        await buyer.evaluate("document.querySelector('#code').value=document.querySelector('#mailbox').textContent;true");
        await customer("verify","verified");
        const edit=async(id,action="add")=>{
            await buyer.click('#products [data-offer="'+id+'"] [data-edit="'+action+'"]');
            await buyer.ready();
            if (!await buyer.evaluate("document.querySelector('#status').dataset.step==='edited'")) throw Error("Cart edit failed");
        };
        const destination=async()=>{
            await buyer.click("#view-cart");
            await buyer.click("#cart-lines [data-action=quote]");
            await buyer.fill("#address","Fixture lane "+index);
            await buyer.fill("#contact","Knock twice");
            await customer("use-address","quoted");
        };
        let extraOrder;
        if (!index) {
            await buyer.resize(1280);
            await buyer.shot("customer-all-shops");
            await buyer.resize(390);
            await buyer.fill("#query","zzzzzz");
            await buyer.visible("#products .empty");
            await buyer.shot("customer-search-empty");
            await buyer.fill("#query","");
            await buyer.click("#products .own [data-edit=add]");
            await buyer.ready();
            await buyer.click('#products [data-offer="'+offers[0]+'"] [data-edit=add]');
            await buyer.visible("dialog[open]");
            await buyer.shot("customer-switch-seller");
            await buyer.click("#confirm");
            await buyer.ready();
            if (!await buyer.evaluate("cart.items.length===1 && cart.items[0].offerId==="+literal(offers[0])))
                throw Error("Seller switch did not replace cart");
        } else if (multi) {
            await edit(groceries[0]);
            await buyer.click("#view-cart");
            await buyer.click("#cart-lines [data-action=quote]");
            await buyer.fill("#address","Fictional lane");
            await buyer.fill("#contact","Ring once");
            await buyer.click("#remember");
            await customer("use-address","quoted");
            // Capture the recovery view without persisting or disclosing any credential.
            await buyer.evaluate(`(()=>{
                const original=window.fetch;
                window.fetch=async (...args)=>{
                    const response=await original(...args);
                    if (args[0]==="/v1/orders" && response.status===201) {
                        window.fetch=original;
                        throw Error("Lost acknowledgement");
                    }
                    return response;
                };
            })()`);
            await customer("submit","error");
            await buyer.shot("customer-recovery");
            await buyer.evaluate("window.lostIntent={key,quote}; true");
            await customer("recover","ordered");
            extraOrder=await buyer.evaluate("document.querySelector('#reference').value");
            const extraCard='[data-order="'+extraOrder+'"]';
            await shop.focus();
            await shop.act("requests");
            await shop.click(extraCard+' [data-action="reportShortage"]');
            await shop.visible("dialog[open] #confirm");
            if (!await shop.evaluate('$("confirm-info").textContent.includes(t("shortageHelp"))'))
                throw Error("Missing shortage hold warning");
            await shop.click("dialog[open] #cancel");
            await shop.ready();
            await shop.act("decline",true,extraCard);
            await manager.focus();
            await manager.act("exceptions");
            await manager.visible(extraCard);
            await manager.matrix("manager-exception-detail",true);
            await manager.act("followup");
            await manager.visible(extraCard+" .next-step");
            await manager.evaluate(`(()=>{
                const original=window.fetch;
                window.fetch=(...args)=>{
                    if (args[0]!=="/v1/staff/partner-exceptions") return original(...args);
                    window.fetch=original;
                    return Promise.reject(new TypeError("Offline"));
                };
            })()`);
            await manager.click('[data-action="refresh"]');
            await manager.visible("#message.error");
            if (await manager.evaluate("!!view.querySelector('[data-order]')")) throw Error("Stale follow-up after disconnect");
            await manager.click('[data-action="refresh"]');
            await manager.ready();
            await manager.visible(extraCard+" .next-step");
            if (!await manager.evaluate('tab==="followup" && ["reviewHold","elapsed","manager","since"].every(k=>$("list").textContent.includes(t(k)))'))
                throw Error("Missing hold guidance on reconnect");
            await buyer.focus();
            await customer("refresh","tracked");
            await buyer.shot("customer-on-hold");
            await buyer.click('[data-page="shop"]');
            await buyer.ready();
            await edit(groceries[0]);
            await edit(groceries[0],"plus");
            await edit(groceries[1]);
            if (!await buyer.evaluate("cart.items.length===2 && packs()===3 && cart.estimate.payablePaise===12000"))
                throw Error("Unexpected two-line cart");
            await buyer.matrix("customer-shop",true);
            await buyer.evaluate("window.scrollTo(0,document.documentElement.scrollHeight);true");
            if (!await buyer.evaluate(`document.querySelector("#products").getBoundingClientRect().bottom <=
                document.querySelector("#bar").getBoundingClientRect().top+1`)) throw Error("Cart bar obscures catalogue");
            await buyer.evaluate(`(()=>{const title=document.querySelector(".product h3");
                title.textContent=title.textContent.repeat(30);})()`);
            await buyer.resize(360);
            await buyer.layout();
            await buyer.resize(390);
            await buyer.click('#view-cart');
            const rice='#cart-lines [data-offer="'+groceries[0]+'"]';
            await buyer.click(rice+' [data-edit=quantity]');
            await buyer.visible("#quantity-dialog[open]");
            await buyer.shot("customer-quantity");
            await buyer.fill("#quantity","3");
            await buyer.click('#quantity-form [value="update"]');
            await buyer.ready();
            if (!await buyer.evaluate("document.querySelector('#status').dataset.step==='error' && packs()===3"))
                throw Error("Stock limit lost the cart");
            await buyer.shot("customer-stock-error");
            await buyer.click(rice+' [data-edit=minus]');
            await buyer.ready();
            await buyer.click(rice+' [data-edit=quantity]');
            await buyer.fill("#quantity","2");
            await buyer.click('#quantity-form [value="update"]');
            await buyer.ready();
            if (!await buyer.evaluate("packs()===3")) throw Error("Quantity entry failed");
            await buyer.matrix("customer-cart");
            await verifyBill("#cart-lines");
            await buyer.click("#cart-lines [data-action=quote]");
            await buyer.ready();
            await buyer.click("#bill button");
            await buyer.shot("customer-saved-address");
        } else await edit(offers[1]);
        if (multi) {
            await buyer.fill("#contact","");
            await buyer.click("#use-once");
            if (!await buyer.evaluate("document.querySelector('#contact').validity.valueMissing && page==='address-page'"))
                throw Error("Required delivery instruction was accepted");
            await buyer.fill("#address","Fixture lane "+index);
            await buyer.fill("#contact","Knock twice");
            await buyer.matrix("customer-address");
            // Editing a saved address replaces #use-address with #saved-actions (never silently overwrites).
            if (!await buyer.evaluate("document.querySelector('#use-address').hidden && !document.querySelector('#saved-actions').hidden"))
                throw Error("Edited saved address did not replace default submit with explicit choices");
            // Pressing Enter on the form (default submit) must also refuse to silently overwrite.
            await buyer.evaluate("document.querySelector('#address-form').dispatchEvent(new Event('submit',{bubbles:true,cancelable:true}))");
            await buyer.click("#update-saved");
            await buyer.visible("dialog[open]");
            await buyer.click("dialog[open] #confirm");
            await buyer.ready();
            if (!await buyer.evaluate("page==='review' && document.querySelector('#status').dataset.step==='quoted'"))
                throw Error("Explicit saved address update did not issue a fresh quote");
            await buyer.matrix("customer-review");
        } else await destination();
        await customer("submit","ordered");
        const order=await buyer.evaluate("document.querySelector('#reference').value");
        if (!/^[0-9a-f-]{36}$/.test(order)) throw Error("Missing customer reference");
        const card='[data-order="'+order+'"]';
        async function checkCash(portal,amount,held) {
            for (const language of ["gu","hi","en"]) {
                await portal.locale(language);
                if (!await portal.evaluate(`(() => {
                    const row=document.querySelector(${literal(card+' .tone')});
                    return t("due")!==t("heldCash") && row.querySelector("span").textContent===t("${held?"withRider":"due"}")
                        && row.querySelector("strong").textContent==="₹${amount}"
                        && row.classList.contains("warning")===${held && amount>0};
                })()`)) throw Error("Incorrect cash custody or customer due");
            }
        }
        const choose='[data-select="'+order+'"]';
        async function checkPickupBoard(released) {
            const riderRef=await manager.evaluate(`(async()=>{
                const row=(await pages(auth+"board","orders")).find(o=>o.orderId===${literal(order)});
                const cases=await pages(staff+"direct-followup","cases");
                if (row?.state!=="packed" || row.progress!=="packed" || row.task!=="assigned" || !row.readyEstimate || !row.riderId ||
                    Boolean(row.riderSeenAt)!==${released} || row.assignable!==${!released} ||
                    cases.some(c=>c.orderId===row.orderId && c.kind==="awaiting_pickup_receipt")!==${released}) return null;
                return short(row.riderId);
            })()`);
            if (!riderRef) throw Error("Unexpected packed assignment or shop release fixture");
            for (const language of ["gu","hi","en"]) {
                await manager.locale(language);
                const check=async held=>{
                    await manager.act("refresh");
                    const errors=await manager.evaluate(`(()=>{
                        const detail=view.querySelector(${literal(".detail "+card)});
                        const label=t("${held?"stock_shortage":"assigned"}");
                        // Hindi uses the same wording for both waits. Check the exact note count too.
                        const notes=[...detail.querySelectorAll("p.note")];
                        return Object.entries({
                            queue:view.querySelector(${literal(".queue "+choose+" .tag")})?.textContent===label,
                            detail:detail.querySelector(".tag")?.textContent===label,
                            rider:detail.textContent.includes(${literal(riderRef)}),
                            followup:${!held} || (detail.textContent.includes(t("reviewHold")) && detail.querySelector("[data-action=followup]")),
                            readyAt:detail.textContent.includes(t("readyAt"))===${!held},
                            wait:${held} ? !["notSeen","waitPickup"].some(k=>detail.textContent.includes(t(k))) :
                                notes.length===1 && notes[0].textContent===t("${released?"waitPickup":"notSeen"}")
                        }).filter(([,ok])=>!ok).map(([name])=>name);
                    })()`);
                    if (errors.length) throw Error("R03-01 "+language+" "+(held?"shortage":released?"released":"assigned")+": "+errors.join(", "));
                };
                await check(false);
                if (released) continue;
                // Project the reviewed hold onto this real, unreleased assignment for one refresh.
                // A persisted shortage would permanently block the existing COD journey.
                await manager.evaluate(`(()=>{
                    const original=pages;
                    pages=async (...args)=>{
                        pages=original;
                        return (await original(...args)).map(o=>o.orderId===${literal(order)}
                            ? {...o,progress:"stock_shortage",assignable:false,riders:[]} : o);
                    };
                })()`);
                await check(true);
            }
            console.error("PASS R03-01 gu/hi/en queue and detail:",released?"real release awaiting receipt":"unseen assignment and synthetic shortage");
        }
        if (multi) await buyer.shot("customer-received");
        if (multi) await verifyBill("#tracking");
        await manager.focus();
        await manager.act("board");
        await manager.click(choose);
        await manager.visible(card);
        if (!await manager.evaluate('view.querySelector(".detail").textContent.includes(t("replyBy"))'))
            throw Error("Pending request has no response deadline");
        await manager.layout();
        await shop.focus();
        await shop.act("requests");
        if (!index) {
            await shop.reload(card+' [data-action="accept"]');
            await reconnect(shop,card+' [data-action="accept"]');
            if (!await shop.evaluate('view.textContent.includes(t("replyBy")) && !view.querySelector(".private")'))
                throw Error("Missing vendor deadline or leaked stop");
            if (!await shop.evaluate(`(async()=>{
                const list=el("section");
                if (attentionCount(list)!==0) return false;
                const original=pages;
                try {
                    const [order]=await pages(vendor+"requests","requests");
                    pages=async()=>[{...order,partnerState:"late"},order];
                    await vendorOrders(list);
                    const late=list.querySelector("article[data-attention]");
                    return !!late && !late.querySelector("[data-action]") && attentionCount(list)===2 &&
                        list.querySelectorAll("[data-action]").length>=2;
                } finally {pages=original;}
            })()`)) throw Error("Mixed overdue/actionable count or empty queue incorrect");
            console.error("PASS vendor pending decision rediscovered on reload and reconnect");
        }
        if (multi) await shop.matrix("vendor-incoming");
        await shop.fill(card+" [name=minutes]","7");
        await shop.act("accept",true,card);
        if (multi) {
            await shop.shot("vendor-packing");
            await buyer.focus();
            await customer("refresh","tracked");
            await buyer.visible("#cancel-order");
            await shop.focus();
            await shop.act("requests");
        }
        await checklist(shop,card,"pack",multi?2:1);
        if (multi) await shop.shot("vendor-waiting");
        await manager.focus();
        await manager.act("board");
        await manager.click(choose);
        if (multi) await manager.matrix("manager-board",true);
        await manager.evaluate(`(()=>{const select=document.querySelector("[name=rider]");
            select.selectedIndex=1;select.dispatchEvent(new Event("change"));})()`);
        await manager.act("assign",true,card);
        if (!index) {
            await checkPickupBoard(false);
            await rider.focus();
            await rider.reload(card+' [data-action="markSeen"]');
            await reconnect(rider,card+' [data-action="markSeen"]');
            if (await rider.evaluate('!!view.querySelector(".private,[data-action=pickup]")'))
                throw Error("Pickup offered before shop handover");
            await rider.evaluate(`(() => {
                const transport=window.fetch;
                window.fetch=async (...args)=>{
                    const r=await transport(...args);
                    if (args[0].endsWith("/seen") && r.ok) {
                        window.fetch=transport;
                        throw Error("Lost seen reply");
                    }
                    return r;
                };
            })()`);
            await rider.click(card+' [data-action="markSeen"]');
            await rider.click('dialog[open] #confirm');
            await rider.visible('[data-action="retry"]');
            await rider.evaluate('window.dispatchEvent(new Event("offline"))');
            if (await rider.evaluate('!!view.querySelector(".note,[data-action=retry]")')) throw Error("Retry details retained");
            await rider.evaluate('window.dispatchEvent(new Event("online"))');
            await rider.visible('[data-action="retry"]');
            if (!await rider.evaluate('view.querySelector(".note").textContent.includes(t("seenHelp")) && view.textContent.includes("#")'))
                throw Error("Missing revalidated retry context");
            await rider.click('[data-action="retry"]');
            await rider.ready();
            await rider.reload(card);
            // Simulate the stale generation that could remain after reassignment away and back.
            if (!await rider.evaluate(`(async()=>{
                const order=view.querySelector("[data-order]").dataset.order;
                const task=await request(auth+"tasks/"+order);
                retry={info:"stale",assignment:{id:order,version:task.assignmentVersion-1}};
                invalidateQueue();
                await run(start,true);
                return !retry && !view.querySelector("[data-action=retry]") && !view.textContent.includes("stale");
            })()`)) throw Error("Stale generation retry restored");
            if (!await rider.evaluate('view.textContent.includes(t("seenByRider")) && !view.querySelector("[data-action=pickup],[data-action=markSeen]")'))
                throw Error("Assignment acknowledgement did not persist or changed custody");
            await manager.focus();
            await manager.act("board");
            await manager.click(choose);
            if (!await manager.evaluate('view.textContent.includes(t("seenByRider"))'))
                throw Error("Manager missing rider acknowledgement");
            console.error("PASS rider rediscovery, lost seen reply, exact retry, manager visibility without pickup");
        }
        if (multi) {
            await buyer.focus();
            await customer("refresh","tracked");
            if (!await buyer.evaluate("document.querySelector('#cancel-order').hidden")) throw Error("Late cancellation offered");
            await buyer.click("#lookup");
            await buyer.shot("customer-lookup");
            await buyer.fill("#reference",extraOrder);
            await customer("find","tracked");
            await buyer.click("#cancel-order");
            await buyer.shot("customer-confirm-cancel");
            await buyer.click("dialog[open] #confirm");
            await buyer.ready();
            if (!await buyer.evaluate("tracked.state==='cancelled' && $('retry').hidden && $('retry').disabled")) throw Error("Cancellation failed");
            await buyer.shot("customer-cancelled");
            if (!await buyer.evaluate(`(async()=>{
                const original={quote,key,orderedId};
                ({quote,key}=window.lostIntent);
                show("pending");
                await run(submit);
                const recovered=tracked.state==="cancelled" && $("status").dataset.step==="tracked";
                ({quote,key,orderedId}=original);
                return recovered;
            })()`)) throw Error("Cancelled recovery showed false new order");
            await buyer.click("#lookup");
            await buyer.fill("#reference",order);
            await customer("find","tracked");
        }
        await shop.focus();
        await shop.act("requests");
        if (multi) await shop.matrix("vendor-handover");
        await checklist(shop,card,"release",multi?2:1);
        if (!index) {
            await manager.focus();
            await manager.act("board");
            await checkPickupBoard(true);
        }
        if (multi) await shop.shot("vendor-released");
        await rider.focus();
        await rider.act("tasks");
        if (await rider.evaluate("!!document.querySelector('.private')")) throw Error("Destination exposed before pickup");
        if (!index) await reconnect(rider,card+' [data-action="pickup"]');
        if (multi) await rider.matrix("rider-pickup");
        await checklist(rider,card,"pickup",multi?2:1);
        await rider.layout();
        if (!await rider.evaluate("document.querySelector('.private').textContent.includes("+literal("Fixture lane "+index)+")"))
            throw Error("Wrong assigned destination");
        if (!index) {
            await reconnect(rider,card+" .private");
            // Revoke the actual session behind a still-rendered stop, then force the foreground check.
            await rider.evaluate('request(auth+"logout",{})');
            await rider.evaluate('document.activeElement.blur(); refreshQueue($("list"),epoch)');
            await rider.visible('[data-action="login"]');
            if (!await rider.evaluate('!view.querySelector("[data-order],.private") && !session && !sessionStorage.length && !localStorage.length'))
                throw Error("Revoked browser retained rider work");
            await rider.fill("[name=loginName]","rider");
            await rider.fill("[name=password]",users.rider.password);
            transmit({login:"rider",reauth:true});
            await rider.fill("[name=code]",await receive());
            await rider.act("login");
            await rider.visible(card+" .private");
            console.error("PASS revoked rider revalidation removed active private stop; fresh MFA restored authorized task");
        }
        if (multi) {
            await rider.matrix("rider-collection");
            await rider.click("summary");
            await rider.shot("rider-report-failure");
            await rider.act("fail",true,card);
            if (await rider.evaluate("!!document.querySelector('.private')")) throw Error("Destination retained after failure");
            await rider.shot("rider-failed");
            await manager.focus();
            await manager.act("followup");
            await manager.act("refresh");
            if (!await manager.evaluate(`!view.querySelector('[data-order="${extraOrder}"]') &&
                ["checkAttempt","parcelHolder","elapsed"].every(k=>$("list").textContent.includes(t(k)))`))
                throw Error("Incorrect post-cancel or failed delivery guidance");
            await manager.matrix("manager-followup",true);
            await manager.act("reviewReport",true,card);
            if (!await manager.evaluate('view.textContent.includes(t("reviewOnly")) && !view.querySelector("[data-action=reviewReport]")'))
                throw Error("Acknowledgement removed or duplicated the unresolved incident");
            await manager.act("reattempt",true,card);
            await manager.act("followup");
            if (await manager.evaluate("!!document.querySelector("+literal(card)+")")) throw Error("Stale follow-up");
        }
        await buyer.focus();
        await customer("refresh","tracked");
        if (multi) await buyer.matrix("customer-tracking");
        await customer("proof","proof");
        const code=await buyer.evaluate("document.querySelector('#delivery-code').textContent");
        await rider.focus();
        await rider.act("tasks");
        if (!index) {
            // Lose the reply only after the real collection commits. The retry button
            // must use the original amount, receipt, version and command key.
            await rider.evaluate(`(() => {
                const fetchOnce=window.fetch;
                window.fetch=async (...args)=>{
                    const result=await fetchOnce(...args);
                    if (args[0].endsWith("/collect") && result.ok) {
                        window.fetch=fetchOnce;
                        throw new Error("Dropped reply");
                    }
                    return result;
                };
            })()`);
            await rider.click(card+' [data-action="collect"]');
            if (!await rider.evaluate("document.querySelector('#confirm-info').textContent.includes('₹95')")) throw Error("Unconfirmed cash amount");
            await rider.shot("rider-cash-confirmation");
            await rider.click("dialog[open] #confirm");
            await rider.visible('[data-action="retry"]');
            if (!await rider.evaluate(`view.textContent.includes("₹95") && view.textContent.includes(${literal(order.slice(-8).toUpperCase())})
                && !view.querySelector(".private")`)) throw Error("Missing retry context or retained destination");
            await rider.shot("rider-retry");
            await rider.click('[data-action="retry"]');
            await rider.ready();
            console.error("PASS lost COD acknowledgement and exact retry");
        } else await rider.act("collect",true,card);
        if (multi) await checkCash(rider,0,false);
        if (multi) await rider.matrix("rider-delivery-proof");
        await rider.fill(card+" [name=proof]",code);
        if (multi) {
            await rider.click(card+' [data-action="deliver"]');
            await rider.click("dialog[open] #cancel");
            await rider.ready();
            if (!await rider.evaluate(`(() => {
                const input=view.querySelector("[name=proof]");
                input.focus(); expireStops($("list"),epoch);
                return !view.querySelector(".private") && document.activeElement===input && input.value.length===6;
            })()`)) throw Error("Refresh or cancelled confirmation interrupted active proof entry");
        }
        await rider.act("deliver",true,card);
        await manager.focus();
        await manager.act("managerCash");
        await manager.layout();
        if (multi) await manager.matrix("manager-cash",true);
        if (multi) await checkCash(manager,120,true);
        if (index===1) {
            await manager.fill(card+" [name=actual]","70");
            await manager.act("handover",true,card);
            await checkCash(manager,50,true);
            await verifyClose(215,165,50,2);
            if (!await manager.evaluate(`(()=>{
                const summary=view.querySelector(".panel summary");
                return summary && summary.classList.contains("warning") &&
                    summary.textContent.includes(t("heldCash")) &&
                    [...view.querySelectorAll("[data-order] summary")].some(s=>
                        s.classList.contains("warning") && s.textContent.includes(t("collectionRef")) &&
                        s.textContent.includes(t("heldCash")) && !s.textContent.includes(t("receipt"))) &&
                    [...view.querySelectorAll("[data-order] summary")].some(s=>
                        s.classList.contains("neutral") && s.textContent.includes(t("closed")));
            })()`)) throw Error("Daily COD discrepancy/reconciled status styling or label mismatch");
            await manager.act("managerCash");
        }
        if (multi) {
            await manager.click(card+' [data-action="handover"]');
            await manager.visible("dialog[open]");
            if (!await manager.evaluate(`["₹120",${literal(order.slice(-8).toUpperCase())}].every(part=>
                document.querySelector("#confirm-info").textContent.includes(part))`)) throw Error("Incomplete cash confirmation");
            await manager.shot("manager-confirm-cash");
            await manager.click("dialog[open] #confirm");
            await manager.ready();
            await manager.shot("manager-reconciled");
        } else await manager.act("handover",true,card);
        if (multi) {
            await verifyClose(335,335,0,3);
            await manager.click(card+" summary");
            await manager.layout();
            if (!await manager.evaluate(`(()=>{
                const summaries=[...view.querySelectorAll("summary")];
                return view.querySelectorAll("[data-order] details .pair").length===7 &&
                    summaries.length>0 && summaries.every(s=>
                        s.classList.contains("neutral") && s.textContent.includes(t("closed")) &&
                        !s.textContent.includes(t("receipt")) &&
                        getComputedStyle(s).color==="rgb(20, 47, 40)") &&
                    [...view.querySelectorAll("[data-order] summary")].every(s=>
                        s.textContent.includes(t("collectionRef")));
            })()`))
                throw Error("Missing split manager receipt, wrong collection label, or non-neutral reconciled summary");
            await manager.matrix("manager-daily-cod",true);
            console.error("PASS read-only daily COD, short and split receipts, three orders and cancelled order excluded");
        }
        await rider.focus();
        await rider.act("riderCash");
        await rider.visible(card);
        if (multi) await rider.shot("rider-cash");
        if (index) await checkCash(rider,0,true);
        await rider.layout();
        await buyer.focus();
        await customer("refresh","tracked");
        if (multi) await buyer.shot("customer-delivered");
        if (multi) await verifyBill("#tracking");
        if (!await buyer.evaluate('$("retry").hidden && $("retry").disabled && tracked.outstandingPaise===0'))
            throw Error("Completed order still due or retryable");
        if (!await buyer.evaluate("document.querySelector('#tracking').textContent.toLowerCase().includes('delivered')"))
            throw Error("Customer did not see delivery");
        if (multi) {
            await buyer.click('[data-page="shop"]');
            await buyer.ready();
            await buyer.click("#destination-link");
            await buyer.click("#remove-address");
            await buyer.click("dialog[open] #confirm");
            await buyer.ready();
            if (!await buyer.evaluate("document.querySelector('#status').dataset.step==='address-removed' && !saved.length"))
                throw Error("Saved address removal failed");
        }
        transmit({completed:order});
        console.error("PASS same purchase: browser checkout, acceptance, packing, assignment, release, pickup, proof, collection, delivery and cash acknowledgement:",login);
    }
    await send("Browser.close");
} finally {
    input.close();
    socket?.close();
    const exited = await Promise.race([stopped.then(()=>true),delay(2000).then(()=>false)]);
    if (!exited) {browser.kill();await stopped;}
}

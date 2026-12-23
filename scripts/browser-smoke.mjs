// Real Chromium, fresh profile, loopback DevTools only. Do not collect network
// traces or dump the DOM: either could disclose the fictional code/credentials.
import {spawn} from "node:child_process";
import {existsSync, readFileSync} from "node:fs";
import {join, resolve} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {once} from "node:events";

import {createInterface} from "node:readline";
const [folder, pin, source, offer, lane, amount, extra] = process.argv.slice(2);
const worker = offer ? createInterface({input:process.stdin})[Symbol.asyncIterator]() : null;
if (worker) console.log = console.error; // stdout is exclusively a private control pipe
if (!["godown","partner"].includes(source)) throw Error("Unknown smoke source");
const profile = resolve(folder, "browser-profile-" + (offer || source));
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
    const until = Date.now() + 12000;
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
    console.log("Real browser:", version.Browser);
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
    const {targetId} = await send("Target.createTarget",{url:"about:blank"});
    const {sessionId} = await send("Target.attachToTarget",{targetId,flatten:true});
    const evaluate = async expression => {
        const result = await send("Runtime.evaluate",{expression,returnByValue:true,awaitPromise:true},sessionId);
        if (result.exceptionDetails) throw Error("Page action failed");
        return result.result.value;
    };
    const origin="https://127.0.0.1:" + Number(process.env.ODE_DEMO_PORT) + "/";
    const navigation=await send("Page.navigate",{url:origin},sessionId);
    if (navigation.errorText) throw Error(navigation.errorText);
    const step = async expected => waitFor(async () => {
        // A handled cart conflict stays visible until the next action finishes.
        const value = await evaluate("!document.querySelector('main')?.inert && document.querySelector('#status')?.dataset.step");
        if (value === "error") throw Error("Demo failed before " + expected);
        return value === expected;
    },expected);
    const click = async selector => {
        if (!await evaluate(`(()=>{const node=document.querySelector(${JSON.stringify(selector)});
            if(!node?.offsetWidth || node.disabled || node.closest("[inert]")) return false;
            node.click(); return true;})()`)) throw Error("Inactive control "+selector);
    };
    const add = async (id,edit="add") => {
        await click("#products "+(id?'[data-offer="'+id+'"]':"."+sourceClass)+' [data-edit="'+edit+'"]');
        await step("edited");
    };
    const sourceClass=source==="partner"?"partner":"own";
    async function search(query) {
        await evaluate(`$("query").value=${JSON.stringify(query)}; $("search-form").requestSubmit(); true`);
        await step("browsed");
    }
    async function searchSmoke() {
        const count=async expected=>{
            if (!await evaluate(`(() => {
                const requests=performance.getEntriesByType("resource").map(r=>new URL(r.name))
                    .filter(url=>url.pathname==="/v1/catalogue");
                performance.clearResourceTimings();
                return requests.length===${expected} && requests.every(url=>url.searchParams.get("limit")==="50");
            })()`)) throw Error("Unexpected catalogue page count; expected "+expected);
        };
        await count(2);
        await evaluate('$("language").value="gu"; $("language").onchange(); true');
        await step("browsed");
        await count(2);
        if (!await evaluate('document.querySelectorAll(".partner .product").length===50')) throw Error("Unbounded catalogue");
        await click("#load-more");
        await step("browsed");
        await count(1);
        if (!await evaluate('new Set(catalogue.filter(i=>i.source==="partner").map(i=>i.offerId)).size===100'))
            throw Error("Cursor did not append unique results");
        await click('[data-source="partner"]');
        await step("browsed");
        await count(1);
        for (const query of ["sabun","soap","સાબુ"]) {
            await search(query);
            await count(1);
            if (!await evaluate(`(async()=>{
                const params=new URLSearchParams({siteId,source:"partner",lang:"gu",q:${JSON.stringify(query)},limit:50});
                const result=await api("/v1/catalogue?"+params);
                return result.items.length===1 && catalogue.length===1 && catalogue[0].offerId===result.items[0].offerId
                    && document.querySelector(".product h3").textContent==="સાબુ";
            })()`)) throw Error("Alias search did not match server");
            await count(1);
        }
        await evaluate(`(() => {
            const original=window.fetch;
            window.fetch=async (...args)=>{
                const response=await original(...args);
                if (String(args[0]).includes("q=Rice")) await new Promise(resolve=>window.releaseQuery=resolve);
                return response;
            };
            $("query").value="Rice"; $("query").oninput();
        })()`);
        await waitFor(()=>evaluate("!!window.releaseQuery"),"delayed search");
        await search("Item 999");
        await evaluate("releaseQuery()");
        await delay(100);
        if (!await evaluate('catalogue.length===1 && catalogue[0].name==="વસ્તુ 999"')) throw Error("Stale search won");
        await evaluate('$("language").value="en"; $("language").onchange(); true');
        await step("browsed");
        await click("#clear-search");
        await step("browsed");
        await click('[data-source="all"]');
        await step("browsed");
        console.log("PASS 1,004 partner offers: initial 2, language 2, more 1, filtered search 1; Gujarati aliases and stale read");
    }
    async function checkAddressStorage() {
        if (!await evaluate(`![localStorage,sessionStorage].some(store =>
            /Fictional lane|Fixture well|Knock twice|Beta Road|Draft Lane|Once Lane|New Gate/i.test(JSON.stringify(store)))`))
            throw Error("Plaintext delivery details in browser storage");
    }
    async function addressRegression() {
        // Observe the actual outgoing quote, not just the editor or review text.
        // The only injected fault is dropping a committed save-new reply.
        await evaluate(`(() => {
            let transport=window.fetch;
            window.addressProbe={writes:[],quotes:[],loseReply:true};
            const inspect=(input,options={})=>{
                const isRequest=typeof Request!=="undefined" && input instanceof Request;
                const rawUrl=isRequest ? input.url : String(input);
                const url=new URL(rawUrl,location.origin);
                const method=String(options.method ?? (isRequest ? input.method : "GET")).toUpperCase();
                const sameOrigin=url.origin===location.origin;
                const write=sameOrigin && url.pathname.startsWith("/v1/addresses/") && !["GET","HEAD"].includes(method);
                return {sameOrigin,path:url.pathname,method,write,id:url.pathname.split("/").pop()};
            };
            window.fetch=async (input,options={})=>{
                const req=inspect(input,options);
                if (req.write) addressProbe.writes.push([req.method,req.path,req.id]);
                if (req.sameOrigin && req.path==="/v1/address-quotes" && req.method==="POST") {
                    const bodyText=options.body ?? (typeof Request!=="undefined" && input instanceof Request
                        ? await input.clone().text() : undefined);
                    const {addressId,addressVersion}=JSON.parse(bodyText);
                    addressProbe.quotes.push([addressId,addressVersion]);
                }
                const response=await transport(input,options);
                if (req.write && response.ok && addressProbe.loseReply) {
                    addressProbe.loseReply=false;
                    throw Error("Lost save reply");
                }
                return response;
            };
            window.addressProbe.verifyWrapper=async ()=>{
                const savedTransport=transport, savedWrites=addressProbe.writes.slice(),
                    savedQuotes=addressProbe.quotes.slice(), savedLose=addressProbe.loseReply;
                transport=async ()=>Response.json({},{status:200});
                addressProbe.writes=[];
                addressProbe.quotes=[];
                addressProbe.loseReply=false;
                try {
                    const probeUrl="/v1/addresses/00000000-0000-0000-0000-000000000001";
                    await window.fetch(probeUrl);
                    await window.fetch(probeUrl,{method:"get"});
                    await window.fetch(new Request(probeUrl));
                    await window.fetch(new Request(probeUrl,{method:"PUT"}),{method:"GET"});
                    await window.fetch(new Request(probeUrl,{method:"HEAD"}));
                    await window.fetch("https://other.invalid"+probeUrl,{method:"PUT"});
                    const afterSafe=addressProbe.writes.slice();
                    await window.fetch(new Request(probeUrl,{method:"PUT"}));
                    await window.fetch(new Request(probeUrl,{method:"GET"}),{method:"put"});
                    await window.fetch(probeUrl,{method:"PUT"});
                    await window.fetch(new URL(probeUrl,location.origin),{method:"PUT"});
                    return {
                        safeCount:afterSafe.length,
                        detected:addressProbe.writes.map(([method,path])=>[method,path])
                    };
                } finally {
                    transport=savedTransport;
                    addressProbe.writes=savedWrites;
                    addressProbe.quotes=savedQuotes;
                    addressProbe.loseReply=savedLose;
                }
            };
        })()`);
        const probeSelf=await evaluate("addressProbe.verifyWrapper()");
        const probeTarget="/v1/addresses/00000000-0000-0000-0000-000000000001";
        if (probeSelf.safeCount!==0 || probeSelf.detected.length!==4 ||
                !probeSelf.detected.every(([method,path])=>method==="PUT" && path===probeTarget))
            throw Error("Address request wrapper misclassified GET or missed PUT");
        const mark=()=>evaluate("addressProbe.writes.length");
        const checkWritesSince=async (before,expected)=>{
            const delta=await evaluate(`addressProbe.writes.slice(${before}).map(([method,path])=>[method,path])`);
            if (JSON.stringify(delta)!==JSON.stringify(expected))
                throw Error("Unexpected address write delta: "+JSON.stringify(delta)+" expected "+JSON.stringify(expected));
        };
        const edit=async value=>evaluate(`$("address").value=${JSON.stringify(value)};
            $("address").dispatchEvent(new Event("input")); true`);
        const select=async id=>evaluate(`$("saved-address").value=${JSON.stringify(id)};
            $("saved-address").dispatchEvent(new Event("change")); true`);
        const checkQuote=async (id,version,expectedWrites,before)=>{
            await step("quoted");
            await checkWritesSince(before,expectedWrites);
            const quotes=await evaluate("addressProbe.quotes.splice(0)");
            if (quotes.length!==1 || quotes[0][0]!==id || quotes[0][1]!==version)
                throw Error("Wrong quote destination/version");
            await checkAddressStorage();
        };
        const beforeSaveNew=await mark();
        await click("#bill button");
        await edit("Beta Road");
        await click("#save-new");
        await waitFor(()=>evaluate('!main.inert && $("status").dataset.step==="error"'),"lost save-new reply");
        await checkAddressStorage();
        await click("#save-new");
        await step("quoted");
        const book=await evaluate(`(async()=> {
            const {addresses}=await api("/v1/addresses");
            return [addresses.length,...["Fictional lane A","Beta Road"].map(label=>
                addresses.find(a=>a.address===label)?.addressId)];
        })()`);
        const [size,a,b]=book;
        if (size!==2 || !a || !b || a===b)
            throw Error("Retry did not preserve the new saved address");
        await checkQuote(b,1,[["PUT","/v1/addresses/"+b],["PUT","/v1/addresses/"+b]],beforeSaveNew);
        const beforeSelectA=await mark();
        await click("#bill button");
        await select(a);
        await click("#use-address");
        await checkQuote(a,1,[],beforeSelectA);
        for (const exit of ["#cart-link",'#navigation [data-page="shop"]','#navigation [data-page="orders"]',"#address-back"]) {
            const beforeExit=await mark();
            await click("#bill button");
            await select(b);
            await edit("Draft Lane");
            await click(exit);
            await waitFor(()=>evaluate('!main.inert && $("address-page").hidden'),"leave address editor");
            if (!await evaluate('!$("basket").hidden')) await click("#cart-link");
            await click("#cart-lines [data-action=quote]");
            await checkQuote(a,1,[],beforeExit);
        }
        const beforeSelectB=await mark();
        await click("#bill button");
        await select(b);
        await click("#use-address");
        await checkQuote(b,1,[],beforeSelectB);
        const beforeNavB=await mark();
        await click('#navigation [data-page="shop"]');
        await step("browsed");
        await click("#cart-link");
        await click("#cart-lines [data-action=quote]");
        await checkQuote(b,1,[],beforeNavB);
        const beforeUpdate=await mark();
        await click("#bill button");
        await edit("Beta Road New Gate");
        await click("#update-saved");
        await checkWritesSince(beforeUpdate,[]);
        if (!await evaluate(`$("confirmation").open &&
            ["New Gate","Knock twice","Fixture well"].every(s=>$("confirm-info").textContent.includes(s))`))
            throw Error("Saved edit requires informed confirmation before PUT");
        await click("#confirm");
        await checkQuote(b,2,[["PUT","/v1/addresses/"+b]],beforeUpdate);
        const beforeOnce=await mark();
        await click("#bill button");
        await edit("Once Lane");
        await click("#use-once");
        await step("quoted");
        const onceDelta=await evaluate(`addressProbe.writes.slice(${beforeOnce})`);
        const once=onceDelta.length===1 ? onceDelta[0][2] : null;
        if (!once || onceDelta[0][0]!=="PUT" || onceDelta[0][1]!=="/v1/addresses/"+once ||
                [a,b].includes(once) || !await evaluate('(async()=> (await api("/v1/addresses")).addresses.length===2)()'))
            throw Error("One-off destination changed the saved book or issued unexpected writes");
        await checkQuote(once,1,[["PUT","/v1/addresses/"+once]],beforeOnce);
        console.log("PASS P2-02: GET/Request/PUT wrapper check; Cart, Shop, Orders, Back quote A without writes; explicit B, save retry, update and use-once");
    }
    async function rejectedCheckout(recovering) {
        await evaluate(`window.beforeDenial=JSON.stringify([key,quote.quoteId,quote.cartVersion,cart?.cartId,sessionStorage.getItem(pendingKey)]);
            csrf="x".repeat(64);true`);
        await click(recovering?"#recover":"#submit");
        await step("rejected");
        if (!await evaluate(`csrf!=="x".repeat(64) && beforeDenial===JSON.stringify(
            [key,quote.quoteId,quote.cartVersion,cart?.cartId,sessionStorage.getItem(pendingKey)]) &&
            (${recovering} ? page==="pending" && !!sessionStorage.getItem(pendingKey) && !$("reload-pending").hidden :
            page==="review" && !!cart && !$("submit").disabled && !$("navigation").hidden && !sessionStorage.getItem(pendingKey))`))
            throw Error("CSRF rejection changed checkout intent or prevented recovery");
        await evaluate(`(() => {
            const original=window.fetch;
            window.fetch=async (...args)=>{
                if (args[0]!=="/v1/orders") return original(...args);
                window.fetch=original;
                return Response.json({error:"origin_denied"},{status:403});
            };
        })()`);
        await click(recovering?"#recover":"#submit");
        await step("rejected");
        if (!await evaluate(`beforeDenial===JSON.stringify([key,quote.quoteId,quote.cartVersion,cart?.cartId,
            sessionStorage.getItem(pendingKey)]) && page==="${recovering?"pending":"review"}"`))
            throw Error("Origin denial lost checkout state");
    }
    async function cleanProfile() {
        const {browserContextId}=await send("Target.createBrowserContext");
        const target=await send("Target.createTarget",{url:"about:blank",browserContextId});
        const clean=await send("Target.attachToTarget",{targetId:target.targetId,flatten:true});
        const read=async expression=>{
            const r=await send("Runtime.evaluate",{expression,returnByValue:true,awaitPromise:true},clean.sessionId);
            if (r.exceptionDetails) throw Error("Clean profile action failed");
            return r.result.value;
        };
        const ready=step=>waitFor(()=>read(`document.querySelector("#status")?.dataset.step==="${step}" && !main.inert`),step);
        await send("Page.navigate",{url:origin},clean.sessionId);
        await ready("ready");
        if (!await read('!sessionStorage.length && !$("reference").value && $("orders").hidden'))
            throw Error("Unexpected private state before sign in");
        await read('$("send").click()');
        await ready("sent");
        await read('$("code").value=$("mailbox").textContent; $("verify").click()');
        await ready("verified");
        await read(`(() => {
            const transport=window.fetch;
            window.creates=0;
            window.fetch=(path,options)=>{
                if (path==="/v1/orders" && options?.method==="POST") creates++;
                return transport(path,options);
            };
            document.querySelector("[data-page=orders]").click();
        })()`);
        await waitFor(()=>read('page==="orders" && !main.inert'),"clean Orders");
        if (!await read(`$("history-list").querySelectorAll("[data-order]").length===2 &&
            !$("reference").value && !$("order-stop").textContent && !sessionStorage.length`))
            throw Error("Clean profile cannot rediscover both orders");
        await read(`(() => {
            const transport=window.fetch;
            window.fetch=async (...args)=>{window.fetch=transport; throw Error("Offline");};
            $("history-refresh").click();
        })()`);
        await ready("error");
        if (await read('$("history-list").childElementCount')) throw Error("Stale orders after failed refresh");
        await read('$("history-refresh").click()');
        await ready("history");
        for (const language of ["gu","hi","en"]) {
            await read(`$("language").value="${language}"; $("language").onchange()`);
            await ready("history");
            if (!await read('document.querySelector("#history-list").textContent.includes(t("originalTotal"))'))
                throw Error("Order history translation missing");
        }
        // Select by the original shop snapshot, without passing any reference from the first tab.
        await read(`[...$("history-list").children].find(n=>n.textContent.includes("Fixture shop"))
            .querySelector("button").click()`);
        await ready("tracked");
        const found=await read("tracked.orderId");
        if (!await read(`tracked.payablePaise===9500 && !$("cancel-order").hidden && $("retry").disabled &&
                $("delivery-code").textContent==="" && !creates`)) throw Error("Recovery changed the order");
        await read('$("order-address").click()');
        await waitFor(()=>read('!main.inert && $("order-stop").textContent.includes("Fictional lane A")'),"order address");
        await read('$("history-back").click()');
        await ready("history");
        if (!await read('!$("order-stop").textContent && !sessionStorage.length && !creates'))
            throw Error("Private stop retained or duplicate checkout attempted");
        if (!await read(`(async()=>{
            const transport=window.fetch;
            let release, started;
            const waiting=new Promise(resolve=>started=resolve);
            window.fetch=async (...args)=>{
                window.fetch=transport;
                const response=await transport(...args);
                await new Promise(resolve=>{release=resolve;started();});
                return response;
            };
            const late=run(()=>historyPage());
            await waiting;
            Object.defineProperty(document,"hidden",{value:true,configurable:true});
            document.dispatchEvent(new Event("visibilitychange"));
            release();
            await late;
            if ($("history-list").childElementCount) return false;
            Object.defineProperty(document,"hidden",{value:false,configurable:true});
            document.dispatchEvent(new Event("visibilitychange"));
            return true;
        })()`)) throw Error("Hidden tab accepted a late history response");
        await ready("history");
        if (!await read(`(async()=>{
            $("reference").value="partial";
            $("reference").oninput();
            Object.defineProperty(document,"hidden",{value:true,configurable:true});
            document.dispatchEvent(new Event("visibilitychange"));
            if ($("history-list").childElementCount || $("reference").value) return false;
            await api("/v1/auth/logout",{});
            Object.defineProperty(document,"hidden",{value:false,configurable:true});
            document.dispatchEvent(new Event("visibilitychange"));
            return true;
        })()`)) throw Error("Hidden history with a reference draft");
        await ready("ready");
        if (!await read(`(async()=>!$("history-list").childElementCount &&
            (await fetch("/v1/orders")).status===401 && (await fetch("/v1/orders/${found}")).status===401)()`))
            throw Error("Order history accessible after logout");
        await send("Target.disposeBrowserContext",{browserContextId});
        return found;
    }
    let rediscovered;
    await step("ready");
    await send("Emulation.setDeviceMetricsOverride",{width:390,height:844,deviceScaleFactor:1,mobile:true},sessionId);
    for (const [button,expected] of [["send","sent"],["verify","verified"],["browse","browsed"],["quote","quoted"],
                                     ["submit","ordered"],["retry","replayed"],["refresh","tracked"],["logout","ready"]]) {
        if (button==="quote") {
            if (!worker && source==="partner") await search("Fixture partner pack");
            await add(offer);
            if (!worker && source==="godown") {
                const original=await evaluate("cart.cartId");
                await search("sabun");
                // Both the godown fixture and the partner Soap have the sabun alias.
                if (!await evaluate('catalogue.length===2 && new Set(catalogue.map(i=>i.source)).size===2 && packs()===1'))
                    throw Error("Search omitted a matching seller");
                await search("Item 999");
                if (!await evaluate('packs()===1 && catalogue.length===1 && catalogue[0].source==="partner" && $("cart-lines").querySelector(".line").dataset.offer===cart.items[0].offerId'))
                    throw Error("Searching across sources lost the selected item");
                await send("Page.reload",{},sessionId);
                await waitFor(()=>evaluate("document.querySelector('#resume-cart')?.offsetWidth && !main.inert"),"saved cart");
                // Simulate terms changing between preview and resume; a stale preview must not enable quoting.
                await evaluate(`(() => {
                    const originalFetch=window.fetch;
                    window.fetch=async (...args)=>{
                        const response=await originalFetch(...args);
                        if (!String(args[0]).startsWith("/v1/carts/")) return response;
                        window.fetch=originalFetch;
                        const changed=await response.json();
                        changed.items[0].warnings=["terms_changed"];
                        changed.estimate={};
                        return Response.json(changed);
                    };
                })()`);
                await click("#resume-cart");
                await step("resumed");
                if (!await evaluate('!quote && !$("cart-lines").querySelector("[data-action=quote]") && $("cart-lines").textContent.includes(t("terms_changed"))'))
                    throw Error("Changed terms restored as current");
                await send("Page.reload",{},sessionId);
                await waitFor(()=>evaluate("document.querySelector('#resume-cart')?.offsetWidth && !main.inert"),"fresh cart");
                await click("#resume-cart");
                await step("resumed");
                if (!await evaluate(`cart.cartId===${JSON.stringify(original)} && packs()===1 && !quote && !key &&
                    !$("basket").hidden && !sessionStorage.length`)) throw Error("Cart not resumed safely");
                await click('[data-page="shop"]');
                await step("browsed");
                await evaluate('$("remember").checked=true');
            }
            if (extra) {
                await add(offer,"plus");
                await add(extra);
                if (Number(amount)===20000) {
                    const before=await evaluate("document.querySelector('#cart-lines').textContent");
                    await click('#products .own [data-edit=add]');
                    await click("dialog[open] #cancel");
                    await waitFor(()=>evaluate("!document.querySelector('main').inert"),"keep cart");
                    if (!await evaluate("document.querySelector('#cart-lines').textContent==="+JSON.stringify(before)))
                        throw Error("Seller switch lost the original cart");
                }
            }
            await click("#view-cart");
            await click("#cart-lines [data-action=quote]");
            await evaluate("document.querySelector('#address').value="+JSON.stringify("Fictional lane "+(lane || "A"))+
                ";document.querySelector('#contact').value='Knock twice';document.querySelector('#landmark').value='Fixture well';true");
        }
        if (button === "verify") {
            await evaluate("document.querySelector('#code').value=document.querySelector('#mailbox').textContent; true");
        }
        if (source==="godown" && button==="submit") {
            await evaluate("quote.cartVersion++; document.querySelector('#submit').click()");
            await step("refresh-required");
            if (!await evaluate("!sessionStorage.getItem('ode.pendingCheckout') && !document.querySelector('#bill').textContent && !cart && !quote && document.querySelector('#submit').disabled"))
                throw Error("Definitive rejection retained stale checkout");
            await click("#browse");
            await step("browsed");
            await add();
            await click("#view-cart");
            await click("#cart-lines [data-action=quote]");
            await step("quoted");
            await click("#bill button");
            await evaluate("document.querySelector('#saved-address').selectedIndex=1;document.querySelector('#saved-address').onchange();true");
            await click("#use-address");
            await step("quoted");
            if (!await evaluate("(async()=>{const r=await fetch('/v1/addresses');return (await r.json()).addresses[0].version===1;})()"))
                throw Error("Unchanged saved address was rewritten");
            await addressRegression();
            await rejectedCheckout(false);
        }
        if (source === "partner" && button === "submit") {
            // Drop only the acknowledgement, after the authoritative server has committed the order.
            await evaluate(`(() => {
                const original = window.fetch;
                window.fetch = async (...args) => {
                    const response = await original(...args);
                    if (args[0] === "/v1/orders" && response.status === 201) {
                        window.fetch = original;
                        throw new Error("Simulated lost response");
                    }
                    return response;
                };
                document.querySelector("#submit").click();
            })()`);
            await waitFor(() => evaluate("document.querySelector('#status').dataset.step === 'error'"),"lost response");
            await checkAddressStorage();
            await send("Page.reload",{},sessionId);
            await waitFor(() => evaluate("document.querySelector('#status')?.dataset.step === 'recover'"),"pending checkout");
            if (!await evaluate(`["shop","navigation","address-page","basket","review"].every(id=>document.getElementById(id).hidden)
                && document.querySelector("#submit").disabled && !document.querySelector("#recover").disabled
                && document.querySelector("#recover").textContent==="Recover submitted order"`))
                throw Error("Unresolved checkout allowed shopping or lost recovery");
            if (!worker) {
                rediscovered=await cleanProfile();
                const pending=await evaluate("sessionStorage.getItem(pendingKey)");
                await evaluate(`(() => {
                    const transport=window.fetch;
                    window.checkWrites=0;
                    window.fetch=async (path,options)=>{
                        if (options?.method==="POST") {
                            checkWrites++;
                            return Response.json({error:"key_conflict"},{status:409});
                        }
                        return transport(path,options);
                    };
                    window.restoreTransport=()=>window.fetch=transport;
                })()`);
                await click("#recover");
                await waitFor(()=>evaluate('!main.inert && $("status").dataset.step==="error"'),"definitive conflict");
                if (!await evaluate('$("status").textContent===t("recoverDenied")')) throw Error("Conflict shown as network loss");
                await click("#check-orders");
                await step("history");
                await click("#history-list [data-order]");
                await step("tracked");
                if (!await evaluate('checkWrites===1 && $("cancel-order").hidden && $("retry").hidden && $("navigation").hidden'))
                    throw Error("Pending history did not remain read-only");
                await click("#back-pending");
                await evaluate("restoreTransport(); true");
                if (await evaluate("sessionStorage.getItem(pendingKey)")!==pending) throw Error("Lost unresolved intent");
                await evaluate(`(() => {
                    const transport=window.fetch;
                    window.fetch=async ()=>{
                        window.fetch=transport;
                        return Response.json({},{status:200});
                    };
                })()`);
                await click("#recover");
                await waitFor(()=>evaluate('!main.inert && page==="pending" && $("status").dataset.step==="error"'),
                    "malformed response keeps recovery open");
                await click("#logout");
                await step("ready");
                if (!pending || await evaluate("sessionStorage.getItem(pendingKey)")!==pending)
                    throw Error("Unconfirmed intent lost on logout");
                await click("#send");
                await step("sent");
                await evaluate('$("code").value=$("mailbox").textContent; true');
                await click("#verify");
                await step("recover");
                if (await evaluate("sessionStorage.getItem(pendingKey)")!==pending)
                    throw Error("Unconfirmed intent lost on reauthentication");
                console.log("PASS malformed recovery reply, sign-out and matching reauthentication preserve exact intent");
            }
            await rejectedCheckout(true);
            await click("#reload-pending");
            await waitFor(()=>evaluate("document.querySelector('#status')?.dataset.step==='recover'"),"recover after denial");
        }
        const replay=button==="submit" && source==="partner";
        if (button==="submit") await evaluate(`(()=>{
            const original=window.fetch;
            window.checkoutStatus=0;
            window.fetch=async(...args)=>{
                const result=await original(...args);
                if(args[0]==="/v1/orders") window.checkoutStatus=result.status;
                return result;
            };
        })()`);
        await click(replay?"#recover":button==="quote"?"#use-address":"#"+button);
        await step(expected);
        if (expected==="verified" || button==="logout") {
            // document.cookie cannot tell deletion from a surviving HttpOnly
            // cookie. Check only its name; never read/log credential values.
            const {cookies} = await send("Network.getCookies",{urls:[origin]},sessionId);
            const present = cookies.some(({name}) => name === "__Host-ode_customer");
            if (present !== (expected === "verified")) throw Error("Unexpected session cookie presence");
        }
        if (expected === "verified") {
            await evaluate("sessionStorage.setItem('ode.pendingCheckout',JSON.stringify({checkoutScope:'previous-customer',key:'fixture-old'}))");
            await send("Page.reload",{},sessionId);
            await waitFor(()=>evaluate("document.querySelector('#status')?.dataset.step==='verified' && !sessionStorage.getItem('ode.pendingCheckout')"),"foreign recovery discarded");
            if (source==="godown") {
                await searchSmoke();
                await click('[data-page="orders"]');
                await step("history");
                if (!await evaluate('$("history-list").textContent.includes(t("noOrders")) && $("history-more").hidden'))
                    throw Error("Missing empty order history");
                await click('[data-page="shop"]');
                await step("browsed");
            }
            if (source==="godown") await evaluate("document.querySelector('#remember').checked=true");
            for (const token of [null, "x".repeat(64)]) {
                const denied = await evaluate(`(async () => {
                    const headers = {"Content-Type":"application/json"};
                    const token = ${JSON.stringify(token)};
                    if (token) headers["X-CSRFToken"] = token;
                    const r = await fetch("/v1/auth/logout", {method:"POST", credentials:"same-origin",
                        headers, body:"{}"});
                    return r.status === 403 && (await r.json()).error === "csrf_denied";
                })()`);
                if (!denied) throw Error("Expected CSRF denial before logout");
            }
            console.log("PASS missing/invalid CSRF; browser session remains active");
        }
        if (expected === "ordered") {
            await checkAddressStorage();
            if (!await evaluate("!destination && !committedDestination && !$('address').value"))
                throw Error("Use-once details survived checkout");
            if (!await evaluate("window.checkoutStatus==="+(source==="partner"?200:201)))
                throw Error("Unexpected create/recover result");
            if (!await evaluate(`!sessionStorage.getItem("ode.pendingCheckout") && !cart &&
                !document.querySelector("#retry").disabled && !document.querySelector("#navigation").hidden &&
                document.querySelector("#submit").disabled && document.querySelector("#review").hidden`))
                throw Error("Confirmed checkout retained stale submit or disabled shopping");
            if (rediscovered) {
                if (await evaluate("tracked.orderId")!==rediscovered) throw Error("Two different recovered orders");
                console.log("PASS clean profile: history after interruption, read retry, snapshot, same order, zero new submits, logout 401");
            }
            if (source === "partner") console.log("PASS recovered committed partner order after lost reply and reload");
        }
        if (await evaluate("document.cookie.includes('ode_customer')")) throw Error("Session readable by page script");
        if (source === "partner" && expected === "quoted" &&
            !await evaluate(JSON.stringify(["Fixture shop", "₹"+(Number(amount || 9500)/100).toString(),"12 min"])+
                ".every(s => document.querySelector('#bill').textContent.includes(s))"))
            throw Error("Partner quote lost seller, total or preparation estimate");
        if (expected === "tracked" && !await evaluate("document.querySelector('#tracking').textContent.toLowerCase().includes(" +
            JSON.stringify(source === "partner" ? "awaiting shop" : "received") + ") && document.querySelector('#proof').disabled"))
            throw Error("Unexpected customer tracking state");
        if (!worker && source === "partner" && expected === "tracked") {
            await click('[data-page="shop"]');
            await step("browsed");
            await search("Fixture partner pack");
            await add();
            await click("#view-cart");
            await click("#cart-lines [data-action=quote]");
            await evaluate(`document.querySelector("#address").value="Fictional new lane";
                document.querySelector("#contact").value="Knock";true`);
            await click("#use-address");
            await step("quoted");
            if (!await evaluate(`document.querySelector("#retry").disabled && !document.querySelector("#submit").disabled
                && document.querySelector("#submit").textContent.startsWith("Place demo order") && !sessionStorage.getItem("ode.pendingCheckout")`))
                throw Error("Replacement quote reused the earlier checkout controls");
        }
        if (worker && expected === "tracked") {
            process.stdout.write((await evaluate("document.querySelector('#reference').value"))+"\n");
            if ((await worker.next()).value !== "picked") throw Error("Operator did not confirm pickup");
            await evaluate("document.querySelector('#refresh').click()");
            await waitFor(() => evaluate("!document.querySelector('#proof').disabled"),"ready for delivery proof");
            await evaluate("document.querySelector('#proof').click()");
            await step("proof");
            if (!await evaluate("/^[0-9]{6}$/.test(document.querySelector('#delivery-code').textContent)"))
                throw Error("Customer did not see delivery proof");
            process.stdout.write("proof-seen\n");
            if ((await worker.next()).value !== "delivered") throw Error("COD not acknowledged");
            await evaluate("document.querySelector('#refresh').click()");
            await step("tracked");
            if (!await evaluate("document.querySelector('#tracking').textContent.toLowerCase().includes('delivered') && document.querySelector('#tracking').textContent.toLowerCase().includes('collected')"))
                throw Error("Browser did not see completed order");
            console.log("PASS same browser order delivered and reconciled:",amount,"paise");
        }
        console.log("PASS",source,expected);
    }
    console.log("PASS session cookie removed from browser jar");
    await send("Browser.close");
} finally {
    socket?.close();
    const exited = await Promise.race([stopped.then(()=>true), delay(2000).then(()=>false)]);
    if (!exited) { browser.kill(); await stopped; }
}

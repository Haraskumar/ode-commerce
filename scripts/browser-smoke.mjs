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
    await send("Page.navigate",{url:"https://127.0.0.1:8765/"},sessionId);
    const step = async expected => waitFor(async () => {
        // A handled cart conflict stays visible until the next action finishes.
        const value = await evaluate("!document.querySelector('main')?.inert && document.querySelector('#status')?.dataset.step");
        if (value === "error") throw Error("Demo failed before " + expected);
        return value === expected;
    },expected);
    await step("ready");
    for (const [button,expected] of [["send","sent"],["verify","verified"],["browse","browsed"],["quote","quoted"],
                                     ["submit","ordered"],["retry","replayed"],["refresh","tracked"],["logout","logged-out"]]) {
        if (button === "browse") await evaluate("document.querySelector('#source').value=" + JSON.stringify(source));
        if (button === "quote") {
            await evaluate("document.querySelector('#address').value="+JSON.stringify("Fictional lane "+(lane || "A"))+
                "; document.querySelector('#contact').value='Knock twice'; document.querySelector('#landmark').value='Fixture well';"+
                (offer ? "document.querySelector('#offer').value="+JSON.stringify(offer)+";" : "")+" true");
        }
        if (button === "quote" && extra) {
            for (const [id,qty] of [[offer,2],[extra,1]]) {
                await evaluate("document.querySelector('#offer').value="+JSON.stringify(id)+
                    "; document.querySelector('#qty').value="+qty+"; document.querySelector('#add-line').click()");
                await waitFor(() => evaluate("!document.querySelector('main').inert"),"cart edit");
            }
            // Before the first shop's goods are claimed, both sellers are browsable.
            if (Number(amount) === 20000) {
                const before = await evaluate("document.querySelector('#cart-lines').textContent");
                await evaluate(`(() => {
                    const select = document.querySelector("#offer");
                    select.value = [...select.options].find(o => !${JSON.stringify([offer,extra])}.includes(o.value)).value;
                    document.querySelector("#add-line").click();
                })()`);
                await waitFor(() => evaluate("!document.querySelector('main').inert"),"mixed seller rejection");
                if (!await evaluate("document.querySelector('#status').textContent.includes('same seller') && " +
                    "document.querySelector('#cart-lines').textContent===" + JSON.stringify(before)))
                    throw Error("Mixed-seller edit did not preserve the original cart");
                await evaluate("document.querySelector('#offer').value=" + JSON.stringify(extra));
            }
        }
        if (button === "verify") {
            await evaluate("document.querySelector('#code').value=document.querySelector('#mailbox').textContent; true");
        }
        if (source==="godown" && button==="submit") {
            await evaluate("quote.cartVersion++; document.querySelector('#submit').click()");
            await step("refresh-required");
            if (!await evaluate("!sessionStorage.getItem('ode.pendingCheckout') && document.querySelector('#bill').textContent==='No quote' && !document.querySelector('#cart-lines').textContent"))
                throw Error("Definitive rejection retained stale checkout");
            await evaluate("document.querySelector('#browse').click()");
            await step("browsed");
            await evaluate("document.querySelector('#saved-address').selectedIndex=1; document.querySelector('#saved-address').onchange();document.querySelector('#quote').click()");
            await step("quoted");
            if (!await evaluate("(async()=>{const r=await fetch('/v1/addresses');return (await r.json()).addresses[0].version===1;})()"))
                throw Error("Unchanged saved address was rewritten");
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
            await send("Page.reload",{},sessionId);
            await waitFor(() => evaluate("document.querySelector('#status')?.dataset.step === 'recover'"),"pending checkout");
            if (!await evaluate(`["source","browse","destination","qty","quote","retry"].every(id => document.getElementById(id).disabled)
                && !document.querySelector("#submit").disabled && document.querySelector("#submit").textContent==="Recover submitted order"`))
                throw Error("Unresolved checkout allowed shopping or lost recovery");
        }
        await evaluate("document.getElementById(" + JSON.stringify(button) + ").click()");
        await step(expected);
        if (expected === "verified" || expected === "logged-out") {
            // document.cookie cannot tell deletion from a surviving HttpOnly
            // cookie. Check only its name; never read/log credential values.
            const {cookies} = await send("Network.getCookies",{urls:["https://127.0.0.1:8765/"]},sessionId);
            const present = cookies.some(({name}) => name === "__Host-ode_customer");
            if (present !== (expected === "verified")) throw Error("Unexpected session cookie presence");
        }
        if (expected === "verified") {
            await evaluate("sessionStorage.setItem('ode.pendingCheckout',JSON.stringify({checkoutScope:'previous-customer',key:'fixture-old'}))");
            await send("Page.reload",{},sessionId);
            await waitFor(()=>evaluate("document.querySelector('#status')?.dataset.step==='verified' && !sessionStorage.getItem('ode.pendingCheckout')"),"foreign recovery discarded");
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
            const code = source === "partner" ? "200" : "201";
            if (!await evaluate("document.querySelector('#status').textContent.startsWith(" + JSON.stringify(code) + ")"))
                throw Error("Unexpected create/recover result");
            if (!await evaluate(`!sessionStorage.getItem("ode.pendingCheckout") &&
                document.querySelector("#submit").textContent==="Place order" && !document.querySelector("#cart-lines").textContent &&
                ["source","browse","destination","qty","retry"].every(id => !document.getElementById(id).disabled) &&
                ["submit","quote","add-line","reset-cart"].every(id => document.getElementById(id).disabled)`))
                throw Error("Confirmed checkout retained stale submit or disabled shopping");
            if (source === "partner") console.log("PASS recovered committed partner order after lost reply and reload");
        }
        if (await evaluate("document.cookie.includes('ode_customer')")) throw Error("Session readable by page script");
        if (source === "partner" && expected === "quoted" &&
            !await evaluate(JSON.stringify(["Fixture shop", "₹"+(Number(amount || 9500)/100).toFixed(2),"12 min"])+
                ".every(s => document.querySelector('#bill').textContent.includes(s))"))
            throw Error("Partner quote lost seller, total or preparation estimate");
        if (expected === "tracked" && !await evaluate("document.querySelector('#tracking').textContent.includes(" +
            JSON.stringify(source === "partner" ? "pending" : "received") + ") && document.querySelector('#proof').disabled"))
            throw Error("Unexpected customer tracking state");
        if (!worker && source === "partner" && expected === "tracked") {
            await evaluate(`document.querySelector("#source").value="partner";
                document.querySelector("#source").onchange(); document.querySelector("#browse").click()`);
            await step("browsed");
            await evaluate(`document.querySelector("#address").value="Fictional new lane";
                document.querySelector("#contact").value="Knock"; document.querySelector("#quote").click()`);
            await step("quoted");
            if (!await evaluate(`document.querySelector("#retry").disabled && !document.querySelector("#submit").disabled
                && document.querySelector("#submit").textContent==="Place order" && !sessionStorage.getItem("ode.pendingCheckout")`))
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
            if (!await evaluate("document.querySelector('#tracking').textContent.includes('delivered') && document.querySelector('#tracking').textContent.includes('collected')"))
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

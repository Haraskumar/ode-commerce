// Real Chromium, fresh profile, loopback DevTools only. Do not collect network
// traces or dump the DOM: either could disclose the fictional code/credentials.
import {spawn} from "node:child_process";
import {existsSync, readFileSync} from "node:fs";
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
const {users,offers} = await receive();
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
    const workforce = "https://127.0.0.1:8765/";
    async function open(url,width) {
        const {browserContextId} = await send("Target.createBrowserContext");
        const {targetId} = await send("Target.createTarget",{url:"about:blank",browserContextId});
        const {sessionId} = await send("Target.attachToTarget",{targetId,flatten:true});
        const evaluate = async expression => {
            const r=await send("Runtime.evaluate",{expression,returnByValue:true,awaitPromise:true},sessionId);
            if (r.exceptionDetails) throw Error("Browser action failed");
            return r.result.value;
        };
        await send("Emulation.setDeviceMetricsOverride",{width,height:790,deviceScaleFactor:2,mobile:true},sessionId);
        await send("Page.navigate",{url},sessionId);
        const ready=async()=>{
            await waitFor(()=>evaluate("document.querySelector('main') && !document.querySelector('main').inert && !document.querySelector('#view')?.inert"),"interface ready");
            if (await evaluate("!!document.querySelector('#message.error')")) throw Error("Operator action rejected");
        };
        const selector = css => "document.querySelector("+literal(css)+")";
        const visible = async css => waitFor(()=>evaluate("!!"+selector(css)),css);
        const click = async css => {
            await visible(css);
            if (!await evaluate("(()=>{const b="+selector(css)+";if(b.disabled || b.closest('[inert]')) return false; b.scrollIntoView({block:'center'}); b.click();return true;})()"))
                throw Error("Inactive control: "+css);
        };
        const fill = async (css,value) => {
            await visible(css);
            await evaluate(selector(css)+".value="+literal(value)+";true");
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
        const layout = async()=>{
            if (!await evaluate("document.documentElement.scrollWidth<=innerWidth && [...document.querySelectorAll('button,input:not([type=checkbox]),select')].every(n=>!n.offsetWidth||n.offsetHeight>=44)"))
                throw Error("Mobile overflow or small control");
        };
        await visible(url===workforce?'[data-action="activate"]':'#send:not(:disabled)');
        await ready();
        return {evaluate,click,fill,act,visible,ready,focus,layout};
    }
    const operators = {};
    for (const login of Object.keys(users)) {
        const page=operators[login]=await open(workforce,login==="rider"?360:390);
        const {fill,act,evaluate,layout}=page;
        await layout();
        await act("activate");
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
            await fill("[name=units]","1");
            await act("report",true);
        }
        console.error("PASS separate activation, MFA, login and narrow viewport:",login);
    }
    const {manager,rider}=operators;
    for (const [index,login] of ["shop-a","shop-b"].entries()) {
        const shop=operators[login];
        const buyer=await open("https://localhost:8766/",390);
        const customer = async (id,step) => {
            await buyer.click("#"+id);
            await waitFor(()=>buyer.evaluate("document.querySelector('#status').dataset.step==="+literal(step)),step);
            await buyer.ready();
        };
        await customer("send","sent");
        await buyer.evaluate("document.querySelector('#code').value=document.querySelector('#mailbox').textContent;true");
        await customer("verify","verified");
        await buyer.fill("#address","Fixture lane "+index);
        await buyer.fill("#contact","Knock twice");
        await buyer.fill("#source","partner");
        await customer("browse","browsed");
        await buyer.fill("#offer",offers[index]);
        await customer("quote","quoted");
        await customer("submit","ordered");
        const order=await buyer.evaluate("document.querySelector('#reference').value");
        if (!/^[0-9a-f-]{36}$/.test(order)) throw Error("Missing customer reference");
        const card='[data-order="'+order+'"]';
        await manager.focus();
        await manager.act("board");
        await manager.visible(card);
        await manager.layout();
        await shop.focus();
        await shop.act("requests");
        await shop.fill(card+" [name=minutes]","7");
        await shop.act("accept",true,card);
        await shop.click(card+" input[type=checkbox]");
        await shop.act("pack",true,card);
        await manager.focus();
        await manager.act("board");
        await manager.act("assign",true,card);
        await shop.focus();
        await shop.act("requests");
        await shop.click(card+" input[type=checkbox]");
        await shop.act("release",true,card);
        await rider.focus();
        await rider.act("tasks");
        await rider.click(card+" input[type=checkbox]");
        await rider.act("pickup",true,card);
        await rider.layout();
        if (!await rider.evaluate("document.querySelector('.private').textContent.includes("+literal("Fixture lane "+index)+")"))
            throw Error("Wrong assigned destination");
        await buyer.focus();
        await customer("refresh","tracked");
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
            await rider.click("dialog[open] #confirm");
            await rider.click('[data-action="retry"]');
            await rider.ready();
            console.error("PASS lost COD acknowledgement and exact retry");
        } else await rider.act("collect",true,card);
        await rider.fill(card+" [name=proof]",code);
        await rider.act("deliver",true,card);
        await manager.focus();
        await manager.act("managerCash");
        await manager.layout();
        await manager.act("handover",true,card);
        await rider.focus();
        await rider.act("riderCash");
        await rider.visible(card);
        await rider.layout();
        await buyer.focus();
        await customer("refresh","tracked");
        if (!await buyer.evaluate("document.querySelector('#tracking').textContent.includes('delivered')"))
            throw Error("Customer did not see delivery");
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

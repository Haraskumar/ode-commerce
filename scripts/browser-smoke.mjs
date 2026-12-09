// Real Chromium, fresh profile, loopback DevTools only. Do not collect network
// traces or dump the DOM: either could disclose the fictional code/credentials.
import {spawn} from "node:child_process";
import {existsSync, readFileSync} from "node:fs";
import {join, resolve} from "node:path";
import {setTimeout as delay} from "node:timers/promises";
import {once} from "node:events";

const [folder, pin] = process.argv.slice(2);
const profile = resolve(folder, "browser-profile");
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
        const value = await evaluate("document.querySelector('#status')?.dataset.step");
        if (value === "error") throw Error("Demo failed before " + expected);
        return value === expected;
    },expected);
    await step("ready");
    for (const [button,expected] of [["send","sent"],["verify","verified"],["quote","quoted"],
                                     ["submit","ordered"],["retry","replayed"],["logout","logged-out"]]) {
        if (button === "verify") {
            await evaluate("document.querySelector('#code').value=document.querySelector('#mailbox').textContent; true");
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
        if (expected === "ordered" && !await evaluate("document.querySelector('#status').textContent.startsWith('201')"))
            throw Error("Expected a new purchase");
        if (await evaluate("document.cookie.includes('ode_customer')")) throw Error("Session readable by page script");
        console.log("PASS",expected);
    }
    console.log("PASS session cookie removed from browser jar");
    await send("Browser.close");
} finally {
    socket?.close();
    const exited = await Promise.race([stopped.then(()=>true), delay(2000).then(()=>false)]);
    if (!exited) { browser.kill(); await stopped; }
}

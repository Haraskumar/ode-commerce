// Local TLS terminator only. One private JSON config on stdin, EOF to drain.
// No URL-derived upstream, HTTP listener, credential logging or certificate installation.
import {readFileSync} from "node:fs";
import {request} from "node:http";
import {createServer} from "node:https";
import {createInterface} from "node:readline";
import {once} from "node:events";
import {X509Certificate} from "node:crypto";
import {isIP} from "node:net";

const local="127.0.0.1";
const safePort=p=>Number.isInteger(p) && p>=1024 && p<=65535 && ![8765,8766].includes(p);
const lines=createInterface({input:process.stdin,terminal:false});
const servers=[];
const refuse=(res,code)=>{
    if (res.headersSent) return res.destroy();
    res.writeHead(code,{"Cache-Control":"no-store","Connection":"close"});
    res.end();
};

function route({authority,upstream,guard},req,res) {
    if (req.headers.host!==authority || req.headersDistinct.host?.length!==1 ||
        !/^\/(?!\/)/.test(req.url) || req.url.includes("\\") ||
        req.headers.upgrade || req.headers["transfer-encoding"]) return refuse(res,400);
    if (Number(req.headers["content-length"] || 0)>4096) return refuse(res,413);
    const headers={host:authority,"x-ode-scheme":"https","x-ode-guard":guard,connection:"close"};
    for (const name of ["origin","referer","cookie","content-length","content-type","authorization",
                        "x-csrftoken","idempotency-key","x-ode-refresh","accept","sec-fetch-site"]) {
        if (req.headers[name]!==undefined) headers[name]=req.headers[name];
    }
    const back=request({hostname:local,port:upstream,method:req.method,path:req.url,headers,agent:false},reply=>{
        const out={...reply.headers,"cache-control":"no-store"};
        for (const h of ["connection","keep-alive","server","transfer-encoding"]) delete out[h];
        res.writeHead(reply.statusCode,out);
        reply.on("error",()=>res.destroy());
        reply.pipe(res);
    });
    // Absolute deadline, not an idle timeout that a trickle can extend.
    const timer=setTimeout(()=>{refuse(res,504); back.destroy();},10000);
    back.on("error",()=>{if (!res.writableEnded) refuse(res,502);});
    res.on("close",()=>{clearTimeout(timer); back.destroy();});
    req.on("error",()=>back.destroy());
    req.pipe(back);
}

async function start(config) {
    const {cert,key,routes}=config;
    const tls={cert:readFileSync(cert),key:readFileSync(key),minVersion:"TLSv1.2",
               headersTimeout:5000,requestTimeout:10000,keepAliveTimeout:3000,handshakeTimeout:5000,
               connectionsCheckingInterval:1000,maxHeaderSize:16384};
    const leaf=new X509Certificate(tls.cert);
    const ports=new Set(),hosts=new Set(),guards=new Set();
    if (routes.length!==2 || Date.now()<Date.parse(leaf.validFrom) || Date.now()>Date.parse(leaf.validTo))
        throw Error();
    for (const route of routes) {
        const url=new URL(route.origin);
        const port=Number(url.port);
        const host=url.hostname;
        if (url.origin!==route.origin || url.protocol!=="https:" ||
            !(isIP(host)?leaf.checkIP(host):leaf.checkHost(host)) ||
            !safePort(port) || !safePort(route.upstream) || !/^[a-f0-9]{64}$/.test(route.guard)) throw Error();
        ports.add(port); ports.add(route.upstream); hosts.add(host); guards.add(route.guard);
        route.authority=url.host;
        const server=createServer(tls,(req,res)=>routeRequest(route,req,res));
        server.maxConnections=48;
        server.setTimeout(15000);
        servers.push(server);
    }
    if (ports.size!==4 || hosts.size!==2 || guards.size!==2) throw Error();
    if (process.argv[2]==="--check") return;
    for (const [i,server] of servers.entries()) {
        server.listen({host:local,port:Number(new URL(routes[i].origin).port),exclusive:true});
        await once(server,"listening");
    }
}
function routeRequest(target,req,res) {
    try { route(target,req,res); } catch { refuse(res,400); }
}
try {
    const input=lines[Symbol.asyncIterator]();
    const first=await input.next();
    await start(JSON.parse(first.value));
    console.log("ready");
    if (process.argv[2]!=="--check") await input.next();
} catch {
    console.error("Private edge refused configuration or bind.");
    process.exitCode=1;
} finally {
    lines.close();
    for (const server of servers) if (server.listening) server.close();
}

"use strict";
const main = document.querySelector("main");
const pendingKey = "ode.pendingCheckout";
const addressFields = ["address","landmark","contact","locality"];
let csrf, challenge, siteId, checkoutScope, cart, quote, key, orderedId, tracked, proofTimer;
let siteActive = true, serviceAreas = [], otherAreaCount = 0;
let destinationId, destinationVersion, destination, committedDestination = null, pendingSaveNew = null, saved = [], addressOrigin;
let resumeCart, nextCart, previousCarts=false;
let catalogue = [], filter = "all", page, busy = false, focusAfter, statusTimer;
let nextOrder, orderEpoch=0, resumeOrder, pendingHistory=false, refreshOrders=false;
let cursors={}, searchTimer, searchVersion=0;
const offerNames=new Map();

async function api(path, data, headers = {}, method = "POST") {
    const options = {credentials:"same-origin",mode:"same-origin",cache:"no-store",signal:AbortSignal.timeout(16000)};
    if (data !== undefined) {
        options.method = method;
        options.headers = {"Content-Type":"application/json","X-CSRFToken":csrf,...headers};
        options.body = JSON.stringify(data);
    }
    const generation=orderEpoch;
    const response = await fetch(path,options);
    const result = await response.json();
    if (data===undefined && path.startsWith("/v1/orders") &&
            (generation!==orderEpoch || document.hidden)) throw {obsolete:true};
    if (!response.ok) throw Object.assign(new Error(),{httpStatus:response.status,code:result.error});
    return result;
}

function status(step="",label="",error=false) {
    clearTimeout(statusTimer);
    const node = $("status");
    node.dataset.step = step;
    node.className = error ? "error" : "";
    node.textContent = label ? t(label) : "";
    if (label && !error && step!=="working") statusTimer = setTimeout(()=>node.textContent="",3500);
}
function show(id) {
    clearTimeout(searchTimer);
    searchVersion++;
    if (page==="address-page" && id!=="address-page") {
        // Leaving the address editor by any route (Back, Shop, Cart, Orders) discards unconfirmed draft edits.
        pendingSaveNew=null;
        destination=committedDestination;
        chooseAddress(committedDestination);
    }
    if (page==="review" && id!=="pending") discardQuote();
    if (page==="orders" && id!=="orders") clearOrders();
    clearProof();
    for (const section of main.querySelectorAll(":scope > section")) section.hidden = section.id!==id;
    page = id;
    $("navigation").hidden = ["login","pending"].includes(id) || pendingHistory;
    $("logout").hidden = id==="login";
    for (const link of $("navigation").children) {
        const active = link.dataset.page===id || (link.dataset.page==="basket" && id==="review");
        link.classList.toggle("current",active);
        if (active) link.setAttribute("aria-current","page");
        else link.removeAttribute("aria-current");
    }
    if (id==="shop" || id==="basket") renderShopping();
    if (id==="orders") renderTracking();
    focusAfter = $(id).querySelector("h1");
    window.scrollTo(0,0);
}
function messageFor(error) {
    if (error.httpStatus===429) return "limit";
    if (error.httpStatus===403) return error.code==="order_restricted"?error.code:"denied";
    if (error.httpStatus===401 || page==="login" && error.httpStatus===400) return "invalid";
    if (error.httpStatus===404) return "notFound";
    if (Object.hasOwn(words,error.code)) return error.code;
    if (error.httpStatus===409) return "stale";
    if (error.httpStatus===400) return "invalidInput";
    return "network";
}
async function run(perform) {
    if (busy) return;
    busy = true;
    focusAfter = document.activeElement;
    main.inert = document.querySelector("header").inert = true;
    status("working","working");
    try {
        await perform();
        if ($("status").dataset.step==="working") status();
    } catch (error) {
        if (error.obsolete) return;
        if (error.httpStatus===401 && page!=="login") {
            if (page==="orders") clearOrders();
            location.reload();
            return;
        }
        status("error",messageFor(error),true);
        if (!page || page==="login" && !challenge && $("send").disabled) $("reload").hidden=false;
        if (page==="pending") status("error",error.httpStatus<500?"recoverDenied":"uncertain",true);
        if (page==="login" && challenge) focusAfter=$("code");
    } finally {
        busy=false;
        main.inert = document.querySelector("header").inert = false;
        if (focusAfter?.tagName==="H1") focusHeading(focusAfter);
        else focusAfter?.focus({preventScroll:true});
        if (refreshOrders && !document.hidden) resumeOrders();
    }
}
function action(id,perform) {
    $(id).onclick = () => run(perform);
}
function control(label,perform,cls="",symbol) {
    const node = el("button",t(label),cls);
    node.type = "button";
    if (symbol) node.prepend(icon(symbol));
    node.onclick = () => run(perform);
    return node;
}
function localize() {
    document.documentElement.lang=lang;
    $("login-languages").replaceChildren(languageChoices());
    for (const node of document.querySelectorAll("[data-t]")) node.textContent=t(node.dataset.t);
    for (const node of document.querySelectorAll("[data-icon]")) {
        if (!node.querySelector(":scope > svg")) node.prepend(icon(node.dataset.icon));
    }
    $("query").placeholder=t("search");
    $("query").setAttribute("aria-label",t("search"));
    $("send").textContent=t(challenge?"resend":"send");
    $("use-address").textContent=t(addressOrigin==="basket"?"review":"useAddress");
    if ($("saved-address").options.length) $("saved-address").options[0].text=t("newAddress");
    renderSiteRegion();
    renderCartLink();
}
$("language").onchange=()=>run(async()=>{
    lang=$("language").value;
    try { localStorage.setItem("ode.language",lang); } catch { /* Preference storage is optional. */ }
    localize();
    if (page==="review") renderReview();
    if (page==="orders") {
        if (tracked) await track(tracked.orderId);
        else await historyPage();
    }
    if (page==="shop" || page==="basket") await browse();
});
for (const button of document.querySelectorAll("[data-page]")) {
    button.onclick=()=>run(async()=>{
        if (pendingHistory) return;
        show(button.dataset.page);
        if (page==="shop") await browse();
        if (page==="orders") await historyPage();
    });
}
action("reload",()=>location.reload());
action("reload-pending",()=>location.reload());

async function bootstrap() {
    csrf=(await api("/v1/auth/csrf")).csrfToken;
}
action("send",async()=>{
    const sent=await api("/v1/auth/customer/challenges",{phone:"+12025550100",purpose:"customer_login"});
    challenge=sent.challengeId;
    $("mailbox").textContent=sent.fictionalDemoCode || t("noMailbox");
    $("verification").hidden=false;
    $("code").value="";
    $("send").className="quiet";
    $("send").textContent=t("resend");
    focusAfter=$("code");
    status("sent");
});
$("verification").onsubmit=event=>{
    event.preventDefault();
    run(async()=>{
        const code=$("code").value;
        $("code").value="";
        await api("/v1/auth/customer/verify",{challengeId:challenge,purpose:"customer_login",code});
        $("mailbox").textContent="";
        challenge=null;
        $("send").disabled=true;
        await bootstrap();
        await enableShopping();
    });
};
function areaReady() {
    return Boolean(siteActive && serviceAreas.length);
}
async function refreshAreaAndAddresses() {
    await loadSite();
    await loadAddresses();
}
async function loadSite() {
    const info=await api("/v1/site?siteId="+encodeURIComponent(siteId));
    siteActive=Boolean(info.active);
    $("intake-note").hidden=!info.intakePaused;
    serviceAreas=Array.isArray(info.areas)?info.areas:[];
    renderSiteRegion();
    syncLocalitySelect(destination?.locality);
    syncAddressActions();
}
function areaDisplay(area) {
    if (!area) return t("region");
    return area.district ? area.village+" · "+area.district : area.label;
}
function renderSiteRegion() {
    $("hero-region").textContent=serviceAreas.length ? areaDisplay(serviceAreas[0]) : t("areaUnavailable");
    $("area-disabled-note").hidden=serviceAreas.length>0;
}
function syncLocalitySelect(selectedId) {
    const select=$("locality");
    select.replaceChildren(...serviceAreas.map(a=>new Option(a.label,a.id)));
    if (selectedId && serviceAreas.some(a=>a.id===selectedId)) select.value=selectedId;
    else if (serviceAreas.length) select.value=serviceAreas[0].id;
    const chosen=serviceAreas.find(a=>a.id===select.value);
    $("locality-note").textContent=chosen ? [chosen.district,chosen.state].filter(Boolean).join(" · ") : "";
}
async function enableShopping(openCarts) {
    pendingSaveNew=null;
    siteId=(await api("/demo/site")).siteId;
    await loadSite();
    await loadAddresses();
    let pending;
    try { pending=JSON.parse(sessionStorage.getItem(pendingKey)); }
    catch (error) {
        if (!(error instanceof SyntaxError)) throw error;
        sessionStorage.removeItem(pendingKey);
    }
    if (pending && pending.checkoutScope===checkoutScope) {
        quote={quoteId:pending.quoteId,cartVersion:pending.cartVersion};
        key=pending.key;
        show("pending");
        status("recover");
        return;
    }
    sessionStorage.removeItem(pendingKey);
    if (!areaReady()) {
        catalogue=[];
        cursors={};
        show("shop");
        status("areaUnavailable","areaUnavailable",true);
        return;
    }
    await cartChoice(openCarts ?? await api("/v1/carts?limit=1"));
    show("shop");
    await browse();
    status("verified");
}
async function cartChoice(result,after=null) {
    // Cursors are UUIDs, not recency. Preview one owned cart at a time; never combine them.
    const entry=result.carts[0];
    resumeCart=null;
    previousCarts=Boolean(after);
    nextCart=result.next;
    if (entry?.siteId===siteId && entry.cartVersion>1) {
        const detail=await api("/v1/carts/"+entry.cartId);
        if (!detail.consumed && detail.items.length && detail.siteId===siteId) resumeCart=detail;
    }
}
function renderCartChoice() {
    const box=$("open-carts");
    box.replaceChildren();
    box.hidden=Boolean(cart || !(resumeCart || nextCart || previousCarts));
    if (box.hidden) return;
    if (resumeCart) {
        const first=resumeCart.items[0].current;
        box.append(el("b",first?.seller || t("checkCart")),
            el("span",resumeCart.items.map(line=>line.quantity+" × "+(line.current?.name || t("checkCart"))).join(", ")));
        for (const warning of new Set(resumeCart.items.flatMap(line=>line.warnings))) box.append(el("p",t(warning),"note bad"));
        const resume=control("resumeCart",async()=>{
            let fresh;
            try { fresh=await api("/v1/carts/"+resumeCart.cartId); }
            catch (error) {
                // The browser session may have changed since the preview.
                if ([401,403,404].includes(error.httpStatus)) return location.reload();
                throw error;
            }
            if (fresh.consumed || !fresh.items.length || fresh.siteId!==siteId) {
                resumeCart=null;
                renderCartChoice();
                throw {code:"refresh_cart"};
            }
            discardQuote();
            cart=fresh;
            resumeCart=nextCart=null;
            previousCarts=false;
            show("basket");
            status("resumed");
        });
        resume.id="resume-cart";
        box.append(resume);
    } else box.append(el("p",t("emptyCart")));
    if (nextCart || previousCarts) box.append(control("anotherCart",async()=>{
        await cartChoice(await api("/v1/carts?limit=1"+(nextCart?"&after="+encodeURIComponent(nextCart):"")),nextCart);
        renderCartChoice();
    },"outline"));
}
async function loadAddresses() {
    let after=null;
    const all=[];
    do {
        const data=await api("/v1/addresses"+(after?"?after="+encodeURIComponent(after):""));
        checkoutScope=data.checkoutScope;
        all.push(...data.addresses);
        after=data.next;
    } while (after);
    const areaIds=new Set(serviceAreas.map(a=>a.id));
    saved=all.filter(a=>a.siteId===siteId && areaIds.has(a.locality));
    otherAreaCount=all.length-saved.length;
    $("other-area-note").hidden=!otherAreaCount;
    const keep=destination && destination.siteId===siteId && areaIds.has(destination.locality) ? destination : null;
    committedDestination=keep;
    chooseAddress(keep);
}
function formatAddressOption(a) {
    const area=serviceAreas.find(item=>item.id===a.locality);
    return a.address+" · "+(area?area.label:a.locality);
}
function formatFullAddress(a) {
    return [
        formatAddressOption(a),
        t("landmark")+": "+(a.landmark || "—"),
        t("contact")+": "+(a.contact || "—"),
    ].join("\n");
}
function chooseAddress(value) {
    destination=value;
    destinationId=value?.addressId ?? crypto.randomUUID();
    destinationVersion=value?.version ?? 0;
    $("house").value="";
    for (const field of addressFields) {
        if (field==="locality") syncLocalitySelect(value?.locality);
        else $(field).value=value?.[field] ?? "";
        $(field).setCustomValidity("");
    }
    $("house").setCustomValidity("");
    $("remember").checked=false;
    $("saved-address").replaceChildren(new Option(t("newAddress"),""),
        ...saved.map(a=>new Option(formatAddressOption(a),a.addressId)));
    $("saved-address").value=value?.saved ? destinationId : "";
    $("saved-label").hidden=!saved.length;
    $("remove-address").hidden=!value?.saved;
    $("other-area-note").hidden=!otherAreaCount;
    syncAddressActions();
}
$("saved-address").onchange=()=>chooseAddress(saved.find(a=>a.addressId===$("saved-address").value) || null);
$("locality").onchange=()=>syncLocalitySelect($("locality").value);
function editAddress(origin) {
    addressOrigin=origin;
    committedDestination=destination;
    $("use-address").textContent=t(origin==="basket"?"review":"useAddress");
    syncAddressActions();
    show("address-page");
}
action("destination-link",()=>editAddress("shop"));
action("address-back",()=>show(addressOrigin));
action("remove-address",async()=>{
    if (!await confirmAction("remove",destination.address+"\n"+t("updateHelp"))) return;
    await api("/v1/addresses/"+destinationId,{expectedVersion:destinationVersion},{},"DELETE");
    saved=saved.filter(a=>a.addressId!==destinationId);
    if (committedDestination?.addressId===destinationId) committedDestination=null;
    pendingSaveNew=null;
    chooseAddress(null);
    status("address-removed","removed");
});
function composedAddress() {
    const house=$("house").value.trim(), street=$("address").value.trim();
    return house ? house+", "+street : street;
}
function addressFormData() {
    const data={
        address:composedAddress(),
        landmark:$("landmark").value.trim(),
        contact:$("contact").value.trim(),
        locality:$("locality").value.trim(),
    };
    return {...data,siteId};
}
function addressData() {
    return {...addressFormData(),saved:Boolean(destination?.saved ? true : $("remember").checked)};
}
function addressFieldsChanged() {
    if (!destination) return true;
    const current=addressFormData();
    return ["address","landmark","contact","locality","siteId"].some(k=>destination[k]!==current[k]);
}
function addressChanged() {
    return !destination || addressFieldsChanged() || (!destination.saved && Boolean($("remember").checked));
}
function syncAddressActions() {
    const unavailable=!siteActive || !serviceAreas.length;
    $("destination").disabled=unavailable;
    $("use-address").disabled=unavailable;
    $("area-disabled-note").hidden=!unavailable;
    if (unavailable) {
        $("saved-actions").hidden=true;
        $("remember-wrap").hidden=true;
        return;
    }
    const editingSaved=Boolean(destination?.saved && addressFieldsChanged());
    $("saved-actions").hidden=!editingSaved;
    $("use-address").hidden=editingSaved;
    $("remember-wrap").hidden=Boolean(destination?.saved);
}
for (const id of ["house","address","landmark","contact","locality","remember"]) {
    $(id).addEventListener("input",syncAddressActions);
    $(id).addEventListener("change",syncAddressActions);
}
async function submitAddress(mode) {
    if (!siteActive || !serviceAreas.length) throw {code:"areaUnavailable"};
    if (!$("address-form").reportValidity()) return;
    const data=addressFormData();
    if (!data.address || !data.contact || !data.locality) throw {code:"invalidInput"};
    if (data.address.length>240) throw {code:"addressTooLong"};
    if (!serviceAreas.some(a=>a.id===data.locality)) throw {code:"unserved_locality"};

    if (mode==="default" && destination?.saved && addressFieldsChanged()) {
        syncAddressActions();
        focusAfter=$("use-once");
        status("choose-mode","chooseSaveMode",true);
        return;
    }
    if (mode==="default" && destination?.saved && !addressFieldsChanged()) {
        committedDestination=destination;
        if (addressOrigin==="basket") await reviewOrder();
        else show("shop");
        return;
    }
    let targetId=destinationId, expectedVersion=destinationVersion, remember=false;
    if (mode==="once") {
        targetId=crypto.randomUUID(); expectedVersion=0; remember=false;
    } else if (mode==="new") {
        const signature=JSON.stringify([checkoutScope,siteId,data.locality,data.address,data.landmark,data.contact]);
        if (pendingSaveNew && pendingSaveNew.signature===signature) targetId=pendingSaveNew.targetId;
        else {
            targetId=crypto.randomUUID();
            pendingSaveNew={signature,targetId};
        }
        expectedVersion=0; remember=true;
    } else if (mode==="update") {
        if (!await confirmAction("updateAddress",formatFullAddress(destination)+"\n→\n"+formatFullAddress(data)+"\n"+t("updateHelp"))) return;
        targetId=destinationId; expectedVersion=destinationVersion; remember=true;
    } else {
        targetId=destinationId; expectedVersion=destinationVersion; remember=$("remember").checked;
    }
    const payload={...data,saved:remember};
    let result;
    try {
        result=await api("/v1/addresses/"+targetId,{...payload,expectedVersion},{},"PUT");
    } catch (error) {
        if (["unserved_locality","refresh_slot"].includes(error.code)) {
            try { await refreshAreaAndAddresses(); } catch { /* Preserve the server rejection message. */ }
        }
        throw error;
    }
    pendingSaveNew=null;
    const nextDestination={...payload,...result};
    if (remember) saved=saved.filter(a=>a.addressId!==targetId);
    if (remember) saved.push(nextDestination);
    destination=committedDestination=nextDestination;
    chooseAddress(destination);
    if (addressOrigin==="basket") await reviewOrder();
    else show("shop");
}
action("use-once",()=>submitAddress("once"));
action("save-new",()=>submitAddress("new"));
action("update-saved",()=>submitAddress("update"));
$("address-form").onsubmit=event=>{
    event.preventDefault();
    run(()=>submitAddress("default"));
};

const sellerKey = item => item.sellerId ?? "godown";
const prep = item => item.prepEstimateMinutes+" "+t("prep");
const packs = () => cart?.items.reduce((n,line)=>n+line.quantity,0) || 0;
const packCount = () => packs()+" "+t(packs()===1?"pack":"packs");
function renderCartLink() {
    $("cart-link").replaceChildren(icon("bag"),t("basket")+(packs()?" ("+packs()+")":""));
}
async function browse(append=false,version=++searchVersion) {
    clearTimeout(searchTimer);
    if (!areaReady()) {
        catalogue=[];
        cursors={};
        renderShopping();
        status("areaUnavailable","areaUnavailable",true);
        return;
    }
    const q=$("query").value.trim();
    const sources=filter==="all"?["partner","godown"]:[filter];
    const items=append?[...catalogue]:[], next={};
    for (const source of sources) {
        if (append && !cursors[source]) continue;
        const params=new URLSearchParams({siteId,source,lang,q,limit:50});
        if (append) params.set("after",cursors[source]);
        const result=await api("/v1/catalogue?"+params);
        if (version!==searchVersion) return;
        for (const item of result.items) items.push({...item,source});
        next[source]=result.next;
    }
    cursors=next;
    catalogue=items;
    for (const item of items) offerNames.set(lang+":"+item.offerId,item.name);
    renderShopping();
    status("browsed");
}
action("browse",browse);
action("load-more",()=>browse(true));
action("clear-search",()=>{ $("query").value=""; focusAfter=$("query"); return browse(); });
$("search-form").onsubmit=event=>{event.preventDefault(); run(browse);};
$("query").oninput=()=>{
    // Typing must remain available while a previous read is in flight.
    clearTimeout(searchTimer);
    const version=++searchVersion;
    catalogue=[];
    cursors={};
    $("load-more").hidden=true;
    $("products").replaceChildren(el("p",t("working")));
    searchTimer=setTimeout(()=>browse(false,version).catch(error=>{
        if (version!==searchVersion) return;
        $("products").replaceChildren();
        status("error",messageFor(error),true);
    }),275);
};
function renderProducts() {
    const query=$("query").value.trim();
    $("load-more").hidden=!Object.values(cursors).some(Boolean);
    const groups=new Map();
    for (const item of catalogue) {
        if (filter!=="all" && item.source!==filter) continue;
        const id=sellerKey(item);
        if (!groups.has(id)) groups.set(id,[]);
        groups.get(id).push(item);
    }
    const products=$("products");
    products.replaceChildren();
    for (const items of groups.values()) {
        const first=items[0], section=el("section","",first.source==="godown"?"own":"partner");
        const title=group("row shop-title",group("inline",icon("store"),el("h2",first.seller)));
        if (first.prepEstimateMinutes) title.append(labelled("clock",prep(first),"inline minor"));
        else title.append(el("small",t("godown")));
        section.append(title,group("shelf",...items.map(productCard)));
        if (first.notice) section.append(el("p",first.notice,"shop-note"));
        products.append(section);
    }
    if (!groups.size) products.append(empty(query?"noResults":"emptyProducts","search"));
}
function renderShopping() {
    renderCartChoice();
    $("where").textContent=destination ? t("deliverTo")+" · "+destination.address : t("addAddress");
    $("filters").replaceChildren(...["all","partner","godown"].map(source=>{
        const button=control(source,()=>{
            filter=source;
            return browse();
        },"outline");
        button.setAttribute("aria-pressed",String(filter===source));
        button.dataset.source=source;
        return button;
    }));
    renderCartLink();
    renderProducts();
    $("summary").replaceChildren(basket(true));
    $("cart-lines").replaceChildren(basket(false));
    $("bar").hidden=!packs();
    if (packs()) {
        const amount=cart.estimate.payablePaise;
        const label=el("span",packCount()+(amount!=null?" · "+money(amount):""));
        label.append(el("small",t(amount!=null?"estimated":"checkCart")));
        $("view-cart").replaceChildren(label,group("inline",el("span",t("viewCart")),icon("next")));
    }
}
action("view-cart",()=>show("basket"));

function productCard(item) {
    const card=el("article","","product");
    card.dataset.offer=item.offerId;
    const info=group("details",el("h3",item.name),el("small",[item.variant,item.pack].filter(Boolean).join(" · ")));
    const price=group("row",el("span",money(item.unitPaise),"price"));
    if (item.mrpPaise>item.unitPaise) price.append(el("s","MRP "+money(item.mrpPaise),"minor"));
    info.append(price);
    card.append(group("art",icon("box")),info);
    if (!item.feeEligible) card.append(el("small",t("excluded")));
    const line=cart?.items.find(l=>l.offerId===item.offerId);
    if (line) card.append(stepper(item,line.quantity));
    else {
        const add=control(item.available?"add":"soldOut",()=>editCart(item,1),"light");
        add.disabled=!item.available;
        add.dataset.edit="add";
        add.setAttribute("aria-label",add.textContent+" · "+item.name+" · "+item.pack+" · "+item.seller);
        card.append(add);
    }
    return card;
}
function stepper(item,qty,editable=false) {
    const adjust=(delta,label)=>{
        const node=control(delta===1?"+":"−",()=>editCart(item,qty+delta));
        node.dataset.edit=delta===1?"plus":"minus";
        node.setAttribute("aria-label",t(label)+" · "+item.name+" · "+item.pack);
        return node;
    };
    const count=editable?control(String(qty),()=>enterQuantity(item,qty),"quantity"):el("b",qty);
    if (editable) {
        count.dataset.edit="quantity";
        count.setAttribute("aria-label",t("quantity")+" · "+item.name+" · "+qty);
    }
    count.setAttribute("aria-live","polite");
    return group("step",adjust(-1,"minus"),count,adjust(1,"plus"));
}

$("quantity-back").onclick=()=>$("quantity-dialog").close();
async function enterQuantity(item,qty) {
    const modal=$("quantity-dialog"), input=$("quantity");
    $("pack-name").textContent=[item.name,item.variant,item.pack].filter(Boolean).join(" · ");
    input.value=qty;
    input.setCustomValidity("");
    modal.returnValue="";
    const answer=new Promise(resolve=>{modal.onclose=()=>resolve(modal.returnValue);});
    modal.showModal();
    input.select();
    if ((await answer)!=="update" || input.valueAsNumber===qty) return;
    if (!Number.isSafeInteger(input.valueAsNumber)) throw {code:"invalidInput"};
    await editCart(item,input.valueAsNumber);
}

async function editCart(item,quantity) {
    const target=focusAfter?.dataset.edit;
    const container=focusAfter?.closest("#summary,#cart-lines,#products") || $("products");
    const current=cart?.items.find(l=>l.offerId===item.offerId);
    const seller=cart?.items[0]?.current;
    const switching=!current && packs() && (!seller || sellerKey(seller)!==sellerKey(item));
    if (switching && !await confirmAction("switch",t("switchHelp")+"\n"+(seller?.seller || t("basket"))+" → "+item.seller)) return;
    // Publish the replacement only after the server accepts its first line.
    const active=(!cart || switching) ? await api("/v1/carts",{siteId}) : cart;
    const path="/v1/carts/"+active.cartId+"/items"+(current?"/"+item.offerId:"");
    const method=!current?"POST":quantity?"PUT":"DELETE";
    const data={cartVersion:active.cartVersion};
    if (!current) data.offerId=item.offerId;
    if (quantity) data.quantity=quantity;
    try {
        cart=await api(path,data,{},method);
        resumeCart=nextCart=null;
        previousCarts=false;
    } catch (error) {
        // Never repeat an increment after a version conflict or an interrupted write.
        if (!switching) {
            try {
                const fresh=await api("/v1/carts/"+active.cartId);
                cart=fresh.consumed?null:fresh;
                renderShopping();
            } catch (readError) {
                if (readError.httpStatus===401) throw readError;
            }
        }
        throw error;
    }
    renderShopping();
    const line=[...container.querySelectorAll("[data-offer]")].find(n=>n.dataset.offer===item.offerId);
    focusAfter=line?.querySelector('[data-edit="'+target+'"]') || line?.querySelector("[data-edit=plus],button") || $("cart-link");
    if (line && !$("bar").hidden) focusAfter.scrollIntoView({block:"nearest"});
    status("edited");
}
function lineRow(item,qty,editable=false) {
    const title=group("description",el("b",(editable?"":qty+" × ")+item.name),
        el("small",[item.variant,item.pack,money(item.unitPaise)].filter(Boolean).join(" · ")));
    if (!item.feeEligible && item.feeEligible!==undefined) title.append(el("small",t("excluded")));
    if (editable) title.append(stepper(item,qty,true));
    const row=group("line",group("pict",icon("box")),title);
    // Display only: cart and order snapshots supply unit price and quantity, quotes also supply line totals.
    const linePaise=item.linePaise ?? item.unitPaise*qty;
    if (Number.isSafeInteger(linePaise)) row.append(el("b",money(linePaise),"price"));
    row.dataset.offer=item.offerId;
    return row;
}
function totals(data,final) {
    return group("totals",pair("items",money(data.goodsPaise)),pair("fee",money(data.feePaise)),
        pair(final?"cod":"estimated",money(data.payablePaise),"total"));
}
function basket(side) {
    const box=group("stack panel");
    if (side) box.append(group("row",group("inline",icon("bag"),el("h2",t("basket"))),el("span",packCount(),"tag good")));
    if (!packs()) {
        box.append(empty("emptyCart","bag"));
        return box;
    }
    const first=cart.items[0].current;
    if (first) box.append(el("b",first.seller));
    if (first?.prepEstimateMinutes) box.append(labelled("clock",prep(first),"inline minor"));
    const lines=group("");
    for (const line of cart.items) {
        if (line.current) {
            const name=offerNames.get(lang+":"+line.offerId) || line.current.name;
            lines.append(lineRow({...line.current,name},line.quantity,true));
        }
        if (line.warnings.length) {
            lines.append(el("p",t(line.warnings[0]),"note bad"),
                control("removeItem",()=>editCart(line,0),"danger"));
        }
    }
    box.append(lines);
    if (first?.delayNotices) box.append(el("small",first.delayNotices[lang]));
    if (cart.estimate.requiresConsolidation) box.append(el("p",t("unsupported_partner_basket"),"note"));
    else if (cart.estimate.payablePaise!=null) {
        box.append(totals(cart.estimate,false),labelled("cash",t("cod"),"inline note good"));
        const next=control(addressChanged()?"deliverTo":"review",reviewOrder,"big");
        next.dataset.action="quote";
        box.append(next);
    }
    box.append(control("reset",async()=>{
        if (!await confirmAction("reset",t("clearHelp"))) return;
        cart=null;
        show("shop");
        status("ready-cart");
    },"quiet"));
    return box;
}

function discardQuote() {
    quote=key=null;
    $("submit").disabled=true;
    $("bill").replaceChildren();
    $("retry").disabled=$("retry").hidden=true;
}
async function reviewOrder() {
    if (!areaReady()) throw {code:"areaUnavailable"};
    if (addressChanged()) return editAddress("basket");
    if (!packs() || cart.estimate.payablePaise==null || cart.estimate.requiresConsolidation) return;
    // Opening the editor is local; check admission only when actually requesting a quote.
    const site=await api("/v1/site?siteId="+encodeURIComponent(siteId));
    $("intake-note").hidden=!site.intakePaused;
    if (site.intakePaused) throw {code:"intake_paused"};
    try {
        quote=await api("/v1/address-quotes",{cartId:cart.cartId,cartVersion:cart.cartVersion,
            addressId:destinationId,addressVersion:destinationVersion,delivery:"immediate",locality:destination.locality});
    } catch (error) {
        if (["unserved_locality","refresh_slot"].includes(error.code)) {
            try { await refreshAreaAndAddresses(); } catch { /* Preserve quote rejection message. */ }
        }
        throw error;
    }
    key=crypto.randomUUID();
    $("retry").disabled=$("retry").hidden=true;
    show("review");
    renderReview();
    status("quoted");
}
function renderReview() {
    // Snapshot names, quantities, charges and timing come only from the accepted-for-review quote.
    const bill=$("bill");
    bill.replaceChildren(labelled("store",quote.items[0].seller),
        group("",...quote.items.map(line=>lineRow(line,line.quantity))),
        group("row",labelled("pin",t("deliverTo")),control("change",()=>editAddress("basket"),"light")),
        el("p",[destination.address,destination.landmark,
            (serviceAreas.find(a=>a.id===destination.locality)?.label || destination.locality),
            destination.contact].filter(Boolean).join(" · ")),
        totals(quote,true));
    if (quote.prepEstimateMinutes) bill.append(labelled("clock",prep(quote)));
    if (quote.notice) bill.append(el("p",quote.delayNotices?.[lang] || quote.notice,"note"));
    if (quote.deliveryEstimate) bill.append(pair("eta",time(quote.deliveryEstimate)));
    bill.append(pair("expires",time(quote.expiresAt),"minor"));
    $("submit").disabled=false;
    $("submit").textContent=t("place")+" · "+money(quote.payablePaise);
}
function checkout() {
    return api("/v1/orders",{quoteId:quote.quoteId,cartVersion:quote.cartVersion,method:"cod"},{"Idempotency-Key":key});
}
async function submit() {
    if (pendingHistory || !quote || !key || !["pending","review"].includes(page)) return;
    const recovering=page==="pending";
    if (!recovering) sessionStorage.setItem(pendingKey,JSON.stringify({quoteId:quote.quoteId,cartVersion:quote.cartVersion,key,checkoutScope}));
    $("submit").disabled=true;
    show("pending");
    let receipt;
    try {
        receipt=await checkout();
        // A truncated or malformed success is not confirmation. Keep the same intent.
        if (!/^[0-9a-f-]{36}$/i.test(receipt?.orderId)) throw {code:"uncertain"};
    } catch (error) {
        if (!error.httpStatus || error.httpStatus>=500) throw error;
        // Middleware rejected this POST, not necessarily the one whose reply was lost.
        if (error.httpStatus===403 && ["csrf_denied","origin_denied"].includes(error.code)) {
            if (!recovering) {
                sessionStorage.removeItem(pendingKey);
                show("review");
                renderReview();
            }
            if (error.code==="csrf_denied") await bootstrap();
            status("rejected",recovering?"recoverDenied":"reviewAgain",true);
            return;
        }
        if (recovering && ([400,401,403,404].includes(error.httpStatus) || error.code==="key_conflict")) throw error;
        if (![400,401,404].includes(error.httpStatus) && !["order_restricted","active_order_limit","address_required",
            "cart_consumed","key_conflict","intake_paused","refresh_quote","refresh_stock","refresh_slot","refresh_cart",
            "godown_consolidation_required"].includes(error.code)) throw error;
        // A definitive rejection invalidates this intent. Exit pending BEFORE optional refresh
        // so a failed metadata/catalogue refresh never traps the user on the pending screen.
        sessionStorage.removeItem(pendingKey);
        discardQuote();
        cart=null;
        if (error.httpStatus===401) { location.reload(); return; }
        const rejection=words[error.code]?error.code:"refresh_quote";
        show("shop");
        status("refresh-required",rejection,true);
        try {
            if (error.code==="intake_paused") await loadSite();
            if (error.code==="refresh_slot") await refreshAreaAndAddresses();
            if (areaReady()) await browse();
        } catch {
            // Optional post-rejection refresh failed; keep shop view and definitive rejection notice.
        }
        status("refresh-required",rejection,true);
        return;
    }
    orderedId=receipt.orderId;
    $("reference").value=orderedId;
    sessionStorage.removeItem(pendingKey);
    // Clear a use-once destination only after order confirmation so the next cart cannot silently reuse it.
    if (destination && !destination.saved) {
        destination=committedDestination=null;
        chooseAddress(null);
    }
    // Keep just the original key and quote for explicit replay until another review.
    $("bill").replaceChildren();
    cart=null;
    catalogue=[];
    cursors={};
    offerNames.clear();
    $("query").value="";
    filter="all";
    renderShopping();
    tracked=null;
    show("orders");
    if (document.hidden) {
        clearOrders();
        resumeOrder={id:orderedId};
        return;
    }
    await track(orderedId);
    if (tracked.state==="received" && !tracked.onHold) status("ordered","placed");
}
action("submit",submit);
action("recover",submit);
action("check-orders",async()=>{
    pendingHistory=true;
    show("orders");
    await historyPage();
});
action("back-pending",()=>{
    pendingHistory=false;
    show("pending");
    status("recover");
});
action("retry",async()=>{
    if (pendingHistory) return;
    const receipt=await checkout();
    if (receipt.orderId!==orderedId) throw {code:"stale"};
    await track(orderedId);
    status("replayed","sameOrder");
});

function clearOrders() {
    orderEpoch++;
    resumeOrder=null;
    tracked=nextOrder=null;
    $("reference").value=$("order-number").textContent="";
    $("history-list").replaceChildren();
    $("history-more").hidden=true;
    renderTracking();
}
async function historyPage(after=null) {
    if (!after) clearOrders();
    const params=new URLSearchParams({limit:10});
    if (after) params.set("after",after);
    let result;
    try {
        result=await api("/v1/orders?"+params);
    } catch (error) {
        if (!error.obsolete) clearOrders();
        throw error;
    }
    const list=$("history-list");
    if (!after && !result.orders.length) list.append(empty("noOrders","list"));
    for (const o of result.orders) {
        const item=el("article","","panel stack");
        const eta=new Date(o.originalDeliveryEstimate).toLocaleString(lang+"-IN",{
            timeZone:"Asia/Kolkata",dateStyle:"medium",timeStyle:"short"
        });
        const open=control("openOrder",async()=>{
            await track(o.orderId);
            focusAfter=$("order-number");
            window.scrollTo(0,0);
        },"light","next");
        open.dataset.order=o.orderId;
        item.append(group("row",el("strong","#"+short(o.orderId)),badge(o.state)),
            labelled("store",o.seller),pair("originalTotal",money(o.originalTotalPaise)),
            pair("originalEta",eta,"minor"),open);
        list.append(item);
    }
    nextOrder=result.next;
    $("history-more").hidden=!nextOrder;
    status("history");
}
action("history-more",()=>historyPage(nextOrder));
action("history-refresh",()=>historyPage());
action("history-back",()=>historyPage());
action("order-address",async()=>{
    const box=$("order-stop");
    box.replaceChildren();
    if (!box.hidden) {box.hidden=true; return;}
    const stop=await api("/v1/orders/"+tracked.orderId+"/destination");
    if (!document.hidden) {
        for (const field of addressFields) if (stop[field]) box.append(el("p",stop[field]));
        box.hidden=false;
    }
});

function clearProof() {
    clearTimeout(proofTimer);
    $("delivery-code").textContent="";
    $("order-stop").replaceChildren();
    $("order-stop").hidden=true;
}
function resumeOrders() {
    if (busy) {refreshOrders=true; return;}
    refreshOrders=false;
    if (page!=="orders") return;
    const {id,draft}=resumeOrder || {};
    resumeOrder=null;
    run(async()=>{
        if (id) await track(id);
        else {
            await historyPage();
            if (draft) $("reference").value=draft;
        }
    });
}
document.addEventListener("visibilitychange",()=>{
    if (document.hidden) {
        clearProof();
        if (page!=="orders") return;
        const resume={id:tracked?.orderId,draft:$("reference").value};
        clearOrders();
        resumeOrder=resume;
        if (dialog.open) dialog.close();
        $("confirm-info").textContent="";
    } else if (page==="orders") resumeOrders();
});
window.addEventListener("pageshow",event=>{if (event.persisted) location.reload();});
function renderTracking() {
    const box=$("tracking"), o=tracked;
    box.replaceChildren();
    clearProof();
    $("pending-return").hidden=!pendingHistory;
    $("history").hidden=Boolean(o);
    $("history-back").hidden=!o;
    $("order-detail").hidden=!o;
    $("lookup-form").hidden=Boolean(o);
    $("lookup").hidden=!o;
    $("proof").disabled=$("proof-box").hidden=o?.onHold || !["assigned","in_transit"].includes(o?.deliveryTask);
    $("retry").hidden=$("retry").disabled=pendingHistory || !o || o.orderId!==orderedId || !key || ["delivered","cancelled"].includes(o.state);
    $("cancel-order").hidden=pendingHistory || !["received","confirmed"].includes(o?.state);
    if (!o) return;
    $("order-number").textContent="#"+short(o.orderId);
    const stage=o.onHold ? o.partnerState : o.deliveryTask || o.partnerState || o.state;
    const heading=o.state==="received" && o.partnerState && !o.onHold ? "received" : "orderStatus";
    box.append(group("row",el("strong",t(heading)),badge(stage)),el("p",o.orderId,"reference minor"));
    if (o.notice) {
        const message=o.deliveryTask==="failed"?t("failedHelp"):o.route==="shop_direct"?
            o.notice:t("paused");
        box.append(el("p",message,"note"));
    }
    if (!["cancelled","delivered"].includes(o.state) && o.deliveryTask!=="failed") {
        if (o.readyEstimate && o.partnerState==="accepted") box.append(pair("readyAt",time(o.readyEstimate)));
        if (o.deliveryEstimate) box.append(pair("eta",time(o.deliveryEstimate)));
    }
    if (o.items?.length) {
        box.append(labelled("store",o.items[0].issuer),group("",...o.items.map(line=>lineRow({
            name:line.label,pack:line.pack,unitPaise:line.price
        },line.qty))));
    }
    if (o.state!=="cancelled") {
        box.append(pair("items",money(o.payablePaise-o.feePaise)),pair("fee",money(o.feePaise)));
    }
    box.append(pair("payment",t(o.payment)),pair("total",money(o.payablePaise),"total"));
    if (o.outstandingPaise!=null) box.append(pair("due",money(o.outstandingPaise)));
}
async function track(id) {
    clearProof();
    if (!/^[0-9a-f-]{36}$/i.test(id)) throw {code:"badReference"};
    try {
        $("order-detail").hidden=true;
        tracked=await api("/v1/orders/"+encodeURIComponent(id)+"?lang="+lang);
    } catch (error) {
        tracked=null;
        renderTracking();
        throw error;
    }
    $("reference").value=tracked.orderId;
    $("history-list").replaceChildren();
    $("history-more").hidden=true;
    renderTracking();
    status("tracked");
}
action("lookup",()=>{
    clearProof();
    $("lookup-form").hidden=!$("lookup-form").hidden;
    if (!$("lookup-form").hidden) {
        focusAfter=$("reference");
        $("reference").select();
    }
});
$("reference").oninput=()=>{
    tracked=null;
    renderTracking();
};
$("lookup-form").onsubmit=event=>{
    event.preventDefault();
    run(()=>track($("reference").value.trim()));
};
action("refresh",()=>track(tracked.orderId));
action("cancel-order",async()=>{
    if (pendingHistory) return;
    const {orderId,version=1}=tracked;
    if (!await confirmAction("cancelOrder","#"+short(orderId)+" · "+t("cancelHelp"))) return;
    try {
        await api("/v1/orders/"+orderId+"/cancel",{expectedVersion:version},{"Idempotency-Key":crypto.randomUUID()});
    } catch (error) {
        await track(orderId);
        if (tracked.state!=="cancelled") throw error;
        return;
    }
    await track(orderId);
    status("cancelled","cancelled");
});
action("proof",async()=>{
    clearProof();
    const result=await api("/v1/orders/"+tracked.orderId+"/delivery-code");
    if (!document.hidden) {
        $("delivery-code").textContent=result.code;
        proofTimer=setTimeout(clearProof,30000);
        $("delivery-code").scrollIntoView({block:"nearest"});
    }
    status("proof");
});
action("logout",async()=>{
    clearOrders();
    await api("/v1/auth/logout",{});
    // An unresolved submit may already have committed. Only a matching verified
    // scope can resume it; enableShopping discards a foreign scope.
    clearOrders();
    try {
        const checked=await fetch(orderedId?"/v1/orders/"+orderedId:"/v1/orders",{credentials:"same-origin",cache:"no-store"});
        if (checked.status!==401) throw {code:"denied"};
    } finally {
        // Never leave private UI behind if the post-logout check loses its reply.
        location.reload();
    }
});
try {
    const preferred=localStorage.getItem("ode.language");
    if (["en","gu","hi"].includes(preferred)) lang=$("language").value=preferred;
} catch { /* No storage access is needed for language selection. */ }
localize();
run(async()=>{
    await bootstrap();
    const session=await fetch("/v1/carts?limit=1",{credentials:"same-origin",cache:"no-store"});
    if (session.ok) return enableShopping(await session.json());
    if (session.status!==401) throw {code:"network"};
    show("login");
    $("send").disabled=false;
    status("ready");
});

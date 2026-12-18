"use strict";
const element = id => document.getElementById(id);
let csrf, challenge, quote, key, order, siteId, hideProofTimer;
let savedAddresses = [], destinationId, destinationVersion, destinationState, cart, checkoutScope;
// Only the original checkout intent survives a tab reload. Never persist a code or session token.
const pendingKey = "ode.pendingCheckout";
const money = paise => "₹" + (paise / 100).toFixed(2);
const reference = () => element("reference").value.trim();
function clearProof() {
    clearTimeout(hideProofTimer);
    element("delivery-code").textContent = "";
}
element("reference").oninput = () => {
    clearProof();
    element("tracking").textContent = "";
    element("proof").disabled = true;
};
document.addEventListener("visibilitychange", () => { if (document.hidden) clearProof(); });

async function api(path, data, headers = {}, method = "POST") {
    const options = {credentials: "same-origin", mode: "same-origin", cache: "no-store"};
    if (data !== undefined) {
        options.method = method;
        options.headers = {"Content-Type": "application/json", "X-CSRFToken": csrf, ...headers};
        options.body = JSON.stringify(data);
    }
    const response = await fetch(path, options);
    const result = await response.json();
    if (!response.ok) {
        const error = new Error(response.status + " " + (result.error || "request failed"));
        error.httpStatus = response.status;
        error.code = result.error;
        throw error;
    }
    return {status: response.status, result};
}

async function bootstrap() {
    csrf = (await api("/v1/auth/csrf")).result.csrfToken;
}

function status(step, message) {
    element("status").dataset.step = step;
    element("status").textContent = message;
}

function action(id, perform) {
    element(id).onclick = async () => {
        if (document.querySelector("main").inert) return;
        document.querySelector("main").inert = true;
        element(id).disabled = true;
        try {
            await perform();
        } catch (error) {
            const message = error.code === "unsupported_partner_basket"
                ? "Your cart is unchanged. Choose an item from the same seller or start a new cart."
                : error.code === "godown_consolidation_required"
                ? "This basket needs godown consolidation, which is not available. Start a new cart."
                : error.message;
            status("error", message);
            // A failed refresh after a definitive rejection must not enable a stale submit.
            if (id !== "submit" || quote) element(id).disabled = false;
        } finally {
            document.querySelector("main").inert = false;
        }
    };
}

action("send", async () => {
    const sent = await api("/v1/auth/customer/challenges", {phone: "+12025550100", purpose: "customer_login"});
    challenge = sent.result.challengeId;
    element("mailbox").textContent = sent.result.fictionalDemoCode || "Demo display disabled";
    element("verify").disabled = false;
    status("sent", "Enter the code from the fictional demo mailbox.");
});
action("verify", async () => {
    await api("/v1/auth/customer/verify", {challengeId: challenge, purpose: "customer_login", code: element("code").value});
    element("code").value = "";
    element("mailbox").textContent = "Cleared";
    await bootstrap();  // verification rotated the CSRF secret
    sessionStorage.removeItem(pendingKey);
    await enableShopping();
    status("verified", "Verified customer session.");
});

function clearAddress() {
    for (const id of ["address","landmark","contact"]) element(id).value = "";
    element("remember").checked = false;
    element("remove-address").disabled = true;
    element("locality").value = "synthetic-ode";
    destinationId = crypto.randomUUID();
    destinationVersion = 0;
    destinationState = null;
}

element("saved-address").onchange = () => {
    clearAddress();
    const address = savedAddresses.find(a => a.addressId === element("saved-address").value);
    if (!address) return;
    for (const id of ["address","landmark","contact","locality"]) element(id).value = address[id];
    element("remember").checked = true;
    element("remove-address").disabled = false;
    destinationId = address.addressId;
    destinationVersion = address.version;
    destinationState = address;
};

action("remove-address", async () => {
    await api("/v1/addresses/"+destinationId,{expectedVersion:destinationVersion},{},"DELETE");
    await enableShopping();
    status("address-removed","Saved address removed. Existing orders keep their original destination.");
});
async function enableShopping() {
    siteId = (await api("/demo/site")).result.siteId;
    savedAddresses = [];
    let after = null;
    do {
        const page = (await api("/v1/addresses" + (after ? "?after="+encodeURIComponent(after) : ""))).result;
        checkoutScope = page.checkoutScope;
        savedAddresses.push(...page.addresses.filter(a => a.siteId === siteId));
        after = page.next;
    } while (after);
    element("saved-address").replaceChildren(new Option("New address",""),
        ...savedAddresses.map(a => new Option(a.address+" · "+a.locality,a.addressId)));
    clearAddress();
    element("destination").disabled = element("qty").disabled = false;
    for (const id of ["source", "browse", "refresh", "logout"]) element(id).disabled = false;
    element("send").disabled = true;
}

element("source").onchange = () => {
    element("offer").replaceChildren();
    element("offer").disabled = element("quote").disabled = element("add-line").disabled = true;
    element("browse").disabled = false;
};

action("browse", async () => {
    siteId = (await api("/demo/site")).result.siteId;
    const params = new URLSearchParams({siteId, source:element("source").value});
    const {items} = (await api("/v1/catalogue?" + params)).result;
    const choices = items.map(item => {
        const option = document.createElement("option");
        option.value = item.offerId;
        option.textContent = [item.seller, item.name, item.pack, money(item.unitPaise),
            item.notice, item.prepEstimateMinutes && item.prepEstimateMinutes + " min estimated preparation"]
            .filter(Boolean).join(" · ");
        return option;
    });
    element("offer").replaceChildren(...choices);
    element("quote").disabled = element("add-line").disabled = element("offer").disabled = !items.length;
    element("browse").disabled = false;
    status("browsed", items.length ? "Select the pack to quote." : "No available packs at this site.");
});

async function addLine() {
    const quantity = Number(element("qty").value);
    if (!Number.isSafeInteger(quantity) || quantity<1) throw new Error("Choose a positive whole quantity.");
    if (!cart) cart = (await api("/v1/carts",{siteId})).result;
    cart = (await api("/v1/carts/"+cart.cartId+"/items",{offerId:element("offer").value,quantity,
        cartVersion:cart.cartVersion})).result;
    const preview = cart.estimate;
    element("cart-lines").textContent = cart.items.map(l => l.quantity+" × "+(l.current?.name || "Unavailable")).join("; ")+
        (preview.payablePaise ? " · Estimated total "+money(preview.payablePaise) : "")+
        (preview.requiresConsolidation ? " · Requires godown consolidation; checkout is not available." : "");
    element("reset-cart").disabled = false;
    element("source").disabled = true;
    element("quote").disabled = Boolean(preview.requiresConsolidation);
}
action("add-line", async () => {
    await addLine();
    element("add-line").disabled = false;
});
function resetCart() {
    cart = null;
    element("cart-lines").textContent = "";
    element("qty").value = "1";
    element("offer").replaceChildren();
    for (const id of ["source","browse","qty","destination"]) element(id).disabled = false;
    for (const id of ["offer","add-line","quote","reset-cart","submit"]) element(id).disabled = true;
    element("submit").textContent = "Place order";
    element("bill").textContent = "No quote";
}
action("reset-cart", async () => {
    resetCart();
    status("ready-cart","Browse to start a new cart.");
});
action("quote", async () => {
    const details = Object.fromEntries(["address","landmark","contact","locality"].map(id => [id,element(id).value.trim()]));
    if (!details.address || !details.locality || !details.contact) throw new Error("Enter an address, locality and contact instructions.");
    const desired = {...details,siteId,saved:element("remember").checked};
    if (!destinationState || Object.keys(desired).some(k => desired[k] !== destinationState[k])) {
        const dest = (await api("/v1/addresses/"+destinationId,{...desired,expectedVersion:destinationVersion},{},"PUT")).result;
        destinationVersion = dest.version;
        destinationState = {...desired,...dest};
        savedAddresses = savedAddresses.filter(a => a.addressId!==destinationId);
        if (desired.saved) savedAddresses.push(destinationState);
        element("saved-address").replaceChildren(new Option("New address",""),
            ...savedAddresses.map(a => new Option(a.address+" · "+a.locality,a.addressId)));
        element("saved-address").value = desired.saved ? destinationId : "";
    }
    if (!cart?.items.length) await addLine();
    quote = (await api("/v1/address-quotes", {cartId: cart.cartId, cartVersion: cart.cartVersion,
        addressId:destinationId, addressVersion:destinationVersion, delivery:"immediate", locality:details.locality})).result;
    element("destination").disabled = true;
    element("bill").textContent = quote.items.map(l => l.seller+" · "+l.quantity+" × "+l.name+" · "+l.pack).join("; ")+": " +
        money(quote.goodsPaise) + " + delivery " + money(quote.feePaise) + " = " +
        money(quote.payablePaise) + " due on delivery. " + (quote.notice || "") +
        (quote.prepEstimateMinutes ? " Estimated preparation: " + quote.prepEstimateMinutes + " min." : "") +
        " Estimated arrival: " + new Date(quote.deliveryEstimate).toLocaleTimeString("en-IN", {timeZone:"Asia/Kolkata"}) + " IST.";
    for (const id of ["source","offer","browse","add-line","reset-cart","qty","quote"]) element(id).disabled = true;
    key = crypto.randomUUID();
    element("retry").disabled = true;
    element("submit").disabled = false;
    status("quoted", "Review the quote before placing the order.");
});
async function checkout() {
    return api("/v1/orders", {quoteId: quote.quoteId, cartVersion: quote.cartVersion,
        method: "cod"}, {"Idempotency-Key": key});
}
action("submit", async () => {
    sessionStorage.setItem(pendingKey, JSON.stringify({quoteId:quote.quoteId,cartVersion:quote.cartVersion,key,checkoutScope}));
    let response;
    try {
        response = await checkout();
    } catch (error) {
        if ([400,401,404].includes(error.httpStatus) || ["order_restricted","active_order_limit","address_required",
            "cart_consumed","key_conflict","refresh_quote","refresh_stock","refresh_slot","refresh_cart",
            "godown_consolidation_required"].includes(error.code)) {
            // Server has rejected this intent; a replacement quote needs another explicit checkout.
            sessionStorage.removeItem(pendingKey);
            quote = key = order = null;
            resetCart();
            if (error.httpStatus===401) { location.reload(); return; }
            await enableShopping();
            status("refresh-required", error.code === "godown_consolidation_required"
                ? "Mixed sellers require godown consolidation, which is not available. Choose one seller."
                : "This quote is no longer usable. Browse and review a new quote.");
            return;
        }
        throw error; // Response may have been lost: retain the exact original key and quote.
    }
    order = response.result.orderId;
    element("reference").value = order;
    await track();
    sessionStorage.removeItem(pendingKey);
    // The cart is consumed. Keep quote/key only for explicit replay until the next quote.
    resetCart();
    element("retry").disabled = false;
    status("ordered", response.status + " · Order received: " + order);
});
action("retry", async () => {
    const response = await checkout();
    if (response.status !== 200 || response.result.orderId !== order) throw new Error("Replay mismatch");
    status("replayed", "200 · Same order returned; no second checkout.");
});
async function track() {
    clearProof();
    element("proof").disabled = true;
    element("tracking").textContent = "";
    const id = reference();
    if (!/^[0-9a-f-]{36}$/i.test(id)) throw new Error("Enter the order reference from your receipt.");
    const {result} = await api("/v1/orders/" + encodeURIComponent(id));
    element("tracking").textContent = [result.state, result.partnerState, result.deliveryTask,
        "Payment: " + result.payment, "Order total: " + money(result.payablePaise), result.notice]
        .filter(Boolean).join(" · ");
    element("proof").disabled = !["assigned","in_transit"].includes(result.deliveryTask);
    element("refresh").disabled = false;
}
action("refresh", async () => {
    await track();
    status("tracked","Showing current order status.");
});
action("proof", async () => {
    clearProof();
    const {result} = await api("/v1/orders/" + encodeURIComponent(reference()) + "/delivery-code");
    element("delivery-code").textContent = result.code;
    hideProofTimer = setTimeout(clearProof, 30000);
    element("proof").disabled = false;
    status("proof","Share this delivery code only at handover.");
});
action("logout", async () => {
    await api("/v1/auth/logout", {});
    const checked = await fetch(order ? "/v1/orders/" + order : "/v1/carts", {credentials: "same-origin", cache: "no-store"});
    if (checked.status !== 401) throw new Error("Logout did not deny private access");
    for (const id of ["source","offer","browse","quote","submit","retry","verify","refresh","proof"]) element(id).disabled = true;
    element("bill").textContent = "No quote";
    element("tracking").textContent = element("reference").value = "";
    element("offer").replaceChildren();
    savedAddresses = [];
    element("saved-address").replaceChildren();
    clearAddress();
    element("destination").disabled = true;
    clearProof();
    sessionStorage.removeItem(pendingKey);
    element("submit").textContent = "Place order";
    cart = quote = key = order = challenge = null;
    element("cart-lines").textContent = "";
    element("reset-cart").disabled = element("add-line").disabled = true;
    await bootstrap();
    element("send").disabled = false;
    status("logged-out", "Logged out · Private access denied (401).");
});
bootstrap().then(async () => {
    const session = await fetch("/v1/carts?limit=1",{credentials:"same-origin",cache:"no-store"});
    if (session.ok) {
        await enableShopping();
        const pending = JSON.parse(sessionStorage.getItem(pendingKey));
        if (pending && pending.checkoutScope===checkoutScope) {
            quote = {quoteId:pending.quoteId,cartVersion:pending.cartVersion};
            key = pending.key;
            for (const id of ["source","browse","destination","qty"]) element(id).disabled = true;
            element("submit").textContent = "Recover submitted order";
            element("submit").disabled = false;
            status("recover","The last checkout has no confirmed response. Recover it before starting another.");
        } else {
            sessionStorage.removeItem(pendingKey);
            status("verified","Session active. Enter your order reference to track it.");
        }
        return;
    }
    if (session.status !== 401) throw new Error("Cannot check session.");
    sessionStorage.removeItem(pendingKey);
    element("send").disabled = false;
    status("ready", "Ready to verify.");
}).catch(error => status("error", error.message));

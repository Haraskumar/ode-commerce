"use strict";
const element = id => document.getElementById(id);
let csrf, challenge, quote, key, order;

async function api(path, data, headers = {}) {
    const options = {credentials: "same-origin", mode: "same-origin", cache: "no-store"};
    if (data !== undefined) {
        options.method = "POST";
        options.headers = {"Content-Type": "application/json", "X-CSRFToken": csrf, ...headers};
        options.body = JSON.stringify(data);
    }
    const response = await fetch(path, options);
    const result = await response.json();
    if (!response.ok) throw new Error(response.status + " " + (result.error || "request failed"));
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
        element(id).disabled = true;
        try {
            await perform();
        } catch (error) {
            status("error", error.message);
            element(id).disabled = false;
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
    element("quote").disabled = false;
    element("logout").disabled = false;
    status("verified", "Verified customer session.");
});
action("quote", async () => {
    const {siteId} = (await api("/demo/site")).result;
    const {items} = (await api("/v1/catalogue?siteId=" + encodeURIComponent(siteId))).result;
    if (!items.length) throw new Error("No available fixture stock");
    let cart = (await api("/v1/carts", {siteId})).result;
    cart = (await api("/v1/carts/" + cart.cartId + "/items",
        {offerId: items[0].offerId, quantity: 1, cartVersion: cart.cartVersion})).result;
    quote = (await api("/v1/quotes", {cartId: cart.cartId, cartVersion: cart.cartVersion,
        delivery: "immediate", locality: "synthetic-ode"})).result;
    const rupees = paise => (paise / 100).toFixed(2);
    element("bill").textContent = quote.items[0].name + ": ₹" + rupees(quote.goodsPaise) +
        " + delivery ₹" + rupees(quote.feePaise) + " = ₹" + rupees(quote.payablePaise) + " due.";
    key = crypto.randomUUID();
    element("submit").disabled = false;
    status("quoted", "Review the quote before placing the order.");
});
async function checkout() {
    return api("/v1/orders", {quoteId: quote.quoteId, cartVersion: quote.cartVersion,
        method: "cod"}, {"Idempotency-Key": key});
}
action("submit", async () => {
    const response = await checkout();
    order = response.result.orderId;
    await api("/v1/orders/" + order);
    element("retry").disabled = false;
    status("ordered", response.status + " · Order received: " + order);
});
action("retry", async () => {
    const response = await checkout();
    if (response.status !== 200 || response.result.orderId !== order) throw new Error("Replay mismatch");
    status("replayed", "200 · Same order returned; no second checkout.");
});
action("logout", async () => {
    await api("/v1/auth/logout", {});
    const checked = await fetch(order ? "/v1/orders/" + order : "/v1/carts", {credentials: "same-origin", cache: "no-store"});
    if (checked.status !== 401) throw new Error("Logout did not deny private access");
    for (const id of ["quote", "submit", "retry", "verify"]) element(id).disabled = true;
    element("bill").textContent = "No quote";
    quote = key = order = challenge = null;
    await bootstrap();
    element("send").disabled = false;
    status("logged-out", "Logged out · Private access denied (401).");
});
bootstrap().then(() => {
    element("send").disabled = false;
    status("ready", "Ready to verify.");
}).catch(error => status("error", error.message));

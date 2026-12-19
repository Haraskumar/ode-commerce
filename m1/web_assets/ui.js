"use strict";
// Shared presentation only. All API values enter the DOM as text.
const $ = id => document.getElementById(id);
const dialog = $("confirmation");
let lang = "en";
const t = key => words[key]?.[{en:0,gu:1,hi:2}[lang]] ?? key;
const short = id => id.slice(-8).toUpperCase();
const prices = new Intl.NumberFormat("en-IN",{maximumFractionDigits:2});
const fractional = new Intl.NumberFormat("en-IN",{minimumFractionDigits:2,maximumFractionDigits:2});
const money = paise => "₹" + (paise%100 ? fractional : prices).format(paise/100);
const time = value => new Date(value).toLocaleTimeString(lang+"-IN",{
    timeZone:"Asia/Kolkata",hour:"numeric",minute:"2-digit"
});

// Browser validation bubbles otherwise use the device language, even after a language change.
document.addEventListener("invalid",event=>{
    const input=event.target;
    if (!input.matches("input")) return;
    input.setCustomValidity("");
    if (input.validity.valueMissing) input.setCustomValidity(t("required"));
    else if (input.validity.patternMismatch && input.maxLength===6) input.setCustomValidity(t("sixDigits"));
    else if (!input.validity.valid) input.setCustomValidity(t(words.checkFields?"checkFields":"invalidInput"));
},true);
document.addEventListener("input",event=>{
    if (event.target.matches("input")) event.target.setCustomValidity("");
});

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
function languageChoices() {
    const menu=$("language"), choices=group("actions language-choices");
    for (const option of menu.options) {
        const button=el("button",option.text,"outline");
        button.type="button";
        button.lang=option.value;
        button.setAttribute("aria-pressed",String(option.selected));
        button.onclick=()=>{
            menu.value=option.value;
            menu.dispatchEvent(new Event("change"));
        };
        choices.append(button);
    }
    return choices;
}
function pair(key,value,cls="") {
    return group("row pair "+cls,el("span",t(key)),el("strong",value));
}
const paths = {
    bag:"M4 7h16l1 14H3L4 7M8 9V6a4 4 0 1 1 8 0v3",
    pin:"M19 10c0 5-7 12-7 12S5 15 5 10a7 7 0 1 1 14 0M15 10a3 3 0 1 1-6 0 3 3 0 0 1 6 0",
    search:"M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0M16 16l5 5",
    clock:"M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M12 6v6l4 2",
    store:"M4 11v10h16V11M2 9l2-6h16l2 6a3.4 3.4 0 0 1-6.7 0 3.3 3.3 0 0 1-6.6 0A3.4 3.4 0 0 1 2 9M9 21v-6h6v6",
    back:"M15 5l-7 7 7 7",next:"M9 5l7 7-7 7",refresh:"M4 10a8 8 0 1 1 2 8M4 4v6h6",
    list:"M5 3h14v18H5zM9 8h6M9 12h6M9 16h4",
    cash:"M2 5h20v14H2zM15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0M5 12h.1M19 12h.1",
    check:"M4 12l5 5 11-11",box:"M3 7l9-5 9 5v10l-9 5-9-5zM3 7l9 5 9-5m-9 5v10M7 4l10 5",
    alert:"M12 3L1.8 21h20.4L12 3zM12 10v4m0 3v.2",
    shield:"M12 2L3 6v5q0 7 9 11 9-4 9-11V6zM8 12l3 3 5-6",
    logout:"M11 4H4v16h7m-1-8h11m-5-5 5 5-5 5"
};
function icon(name) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns,"svg");
    svg.setAttribute("viewBox","0 0 24 24");
    svg.setAttribute("aria-hidden","true");
    svg.setAttribute("class","icon");
    const path = document.createElementNS(ns,"path");
    path.setAttribute("d",paths[name]);
    svg.append(path);
    return svg;
}
function labelled(name,label,cls="inline") {
    return group(cls,icon(name),el("span",label));
}
function empty(key,name="box") {
    return labelled(name,t(key),"panel empty");
}
function badge(key) {
    const node = el("span",t(key),"tag");
    if (["failed","declined","late","cancelled","stock_shortage","failed_delivery","overage","window_unavailable"].includes(key))
        node.classList.add("bad");
    else if (["delivered","ready","packed","closed","confirmed"].includes(key)) node.classList.add("good");
    else if (["assigned","in_transit","accepted","dispatched"].includes(key)) node.classList.add("blue");
    return node;
}
function confirmAction(action,info) {
    $("confirm-title").textContent = t(action);
    $("confirm-info").textContent = info;
    $("cancel").textContent = t("cancel");
    $("confirm").textContent = t("confirm");
    $("confirm").classList.toggle("danger",["cancelOrder","decline","remove","logout-all"].includes(action));
    dialog.returnValue = "";
    return new Promise(resolve => {
        dialog.onclose = () => resolve(dialog.returnValue==="ok");
        dialog.showModal();
    });
}
function focusHeading(node) {
    if (!node) return;
    node.tabIndex = -1;
    node.focus({preventScroll:true});
    node.scrollIntoView({block:"nearest"});
}

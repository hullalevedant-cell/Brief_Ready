const { JSDOM } = require("jsdom");
const BASE = "http://127.0.0.1:8766";
const sleep = ms => new Promise(r => setTimeout(r, ms));
const REQ = "Hi! We need a modern website for our bakery. It needs 5 pages and a contact form. I will send the photos later. It should be live by 20 December.";
(async () => {
  let cookie = "";
  const dom = await JSDOM.fromURL(BASE + "/", { runScripts: "dangerously", resources: "usable", pretendToBeVisual: true,
    beforeParse(w) {
      w.fetch = async (u, o = {}) => {
        const hdrs = Object.assign({}, o.headers || {});
        if (cookie) hdrs.Cookie = cookie;
        const r = await fetch(new URL(u, BASE), Object.assign({}, o, { headers: hdrs }));
        const sc = r.headers.get("set-cookie");
        if (sc) cookie = sc.split(";")[0];
        return r;
      };
      w.confirm = () => true;
      Object.defineProperty(w.navigator, "clipboard", { value: { writeText: async () => {} } });
    } });
  const w = dom.window, d = w.document, app = d.getElementById("app");
  const wait = async (fn, label) => { for (let i = 0; i < 60; i++) { if (fn()) return; await sleep(100); } throw new Error("timeout: " + label); };
  const stray = () => [...app.childNodes].filter(n => n.nodeType !== 1).map(n => n.textContent);
  const btn = t => [...d.querySelectorAll("button")].find(b => b.textContent.trim() === t);

  await wait(() => d.getElementById("demo-login-btn") || d.querySelector("h2"), "auth or dashboard");
  if (d.getElementById("demo-login-btn")) {
    d.getElementById("demo-login-btn").click();
  }
  await wait(() => d.querySelector("h2"), "dashboard");
  console.log("dashboard stray text nodes:", JSON.stringify(stray()));
  const [name, cust] = d.querySelectorAll("input");
  name.value = "Bakery website"; cust.value = "Riya";
  btn("Create project").click();
  await wait(() => d.querySelector(".frow"), "project page");
  console.log("project loaded, rows:", d.querySelectorAll(".frow").length, "| stray text nodes:", JSON.stringify(stray()));

  d.querySelector("textarea").value = REQ; d.querySelector("textarea").dispatchEvent(new w.Event("input"));
  btn("Parse with AI").click();
  await wait(() => d.querySelector(".frow.s-confirmed"), "fields to fill after parse");
  const rows = [...d.querySelectorAll(".frow")].map(r => ({ label: r.querySelector("b").textContent, status: r.className.replace("frow s-", ""), value: r.querySelector(".val").textContent, quote: (r.querySelector(".q") || {}).textContent }));
  console.log("AFTER PARSE:"); rows.filter(r => r.value).forEach(r => console.log(" ", r.status.padEnd(9), r.label, "=>", r.value, r.quote ? "  " + r.quote : ""));
  console.log("progress text:", d.querySelector(".card .mut").textContent, "| tiles:", [...d.querySelectorAll(".tile")].map(t => t.textContent).join(" / "));
  console.log("steps:", [...d.querySelectorAll(".step.on")].map(s => s.textContent).join(","), "| stray:", JSON.stringify(stray()));

  btn("Draft confirmation email").click();
  await wait(() => d.querySelectorAll("textarea").length > 1 && d.querySelectorAll("textarea")[1].value.length > 20, "email draft");
  console.log("EMAIL BODY (first 420 chars):\n" + d.querySelectorAll("textarea")[1].value.slice(0, 420));
  btn("Mark as sent").click();
  await wait(() => d.querySelector(".frow.s-awaiting"), "awaiting");
  console.log("after mark sent -> awaiting rows:", d.querySelectorAll(".frow.s-awaiting").length, "| step:", d.querySelector(".step.on").textContent);

  const ta = d.querySelector("textarea"); ta.value = "Budget is Rs 20000. Actually we need 7 pages."; ta.dispatchEvent(new w.Event("input"));
  btn("Parse with AI").click();
  await wait(() => app.textContent.includes("Needs your approval"), "approval card");
  const card = [...d.querySelectorAll(".card")].find(c => c.textContent.includes("Needs your approval"));
  console.log("APPROVAL CARD TEXT:", card.textContent.replace(/\s+/g, " ").slice(0, 400));
  console.log("buttons in card:", [...card.querySelectorAll("button")].map(b => b.textContent));
  btn("Approve").click();
  await wait(() => [...d.querySelectorAll(".frow")].some(r => r.querySelector(".val").textContent === "7 pages"), "approved value applied");
  console.log("after approve pages =", [...d.querySelectorAll(".frow")].find(r => r.querySelector("b").textContent.startsWith("Pages")).querySelector(".val").textContent);
  w.close(); process.exit(0);
})().catch(e => { console.error("FAILED:", e.message); process.exit(1); });

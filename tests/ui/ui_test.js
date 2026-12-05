const {JSDOM} = require("jsdom");
const base = "http://127.0.0.1:8765/";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
let failures = 0;
const check = (name, cond, extra = "") => { console.log((cond ? "PASS " : "FAIL ") + name + (cond ? "" : "  -> " + extra)); if (!cond) failures++; };

(async () => {
  const html = await (await fetch(base)).text();
  const dom = new JSDOM(html, {url: base, runScripts: "dangerously", pretendToBeVisual: true,
    beforeParse(w) { w.fetch = (u, o) => fetch(new URL(u, base), o); w.scrollTo = () => {}; w.confirm = () => true; }});
  const w = dom.window, d = w.document, $ = (id) => d.getElementById(id);
  const errors = []; w.addEventListener("error", (e) => errors.push(e.message));
  const waitFor = async (fn, label, ms = 15000) => { const t = Date.now(); while (Date.now() - t < ms) { try { if (fn()) return true; } catch {} await sleep(100); } check("timeout: " + label, false); return false; };
  const ask = async (q, mode) => { $("q").value = q; if (mode) $("mode").value = mode; $("ask").click(); };
  const outText = () => $("out").textContent;

  await waitFor(() => $("health").textContent.includes("DB: up"), "health");
  check("health shows DB up and KB docs", /knowledge base: \d+ docs/.test($("health").textContent), $("health").textContent);
  await waitFor(() => $("history").textContent.includes("Nothing here yet"), "empty history");
  check("new conversation message shown", $("convo").textContent.includes("New conversation"));
  check("example + follow-up + risky chips rendered", $("examples").children.length === 11, String($("examples").children.length));

  // ---- turn 1
  await ask("Show the 10 most expensive products");
  await waitFor(() => outText().includes("answered") && $("out").querySelector("table"), "turn 1 result");
  check("turn 1: SQL shown", $("out").querySelector("pre").textContent.includes("ORDER BY"));
  check("turn 1: 10 result rows", $("out").querySelectorAll("tbody tr").length === 10, String($("out").querySelectorAll("tbody tr").length));
  check("turn 1: explanation shown", outText().includes("Here is the answer in plain words."));
  check("turn 1: saved as turn 1", outText().includes("saved to history as turn 1"));
  check("turn 1: bar chart for (label, number) result", !!$("out").querySelector(".bars"));
  check("turn 1: input cleared", $("q").value === "");
  await waitFor(() => $("convo").textContent.includes("1 question"), "convo bar");
  check("conversation bar counts 1 question", $("convo").textContent.includes("1 question"), $("convo").textContent);
  check("placeholder switches to follow-up hint", $("q").placeholder.includes("follow-up"));

  // ---- turn 2: follow-up
  await ask("Now show only the top 3");
  await waitFor(() => outText().includes("Interpreted as") && $("out").querySelectorAll("tbody tr").length === 3, "turn 2 result");
  check("turn 2: interpreted-as shown", outText().includes("Interpreted as: Show only the 3 most expensive products"), outText().slice(0, 200));
  check("turn 2: 3 rows", $("out").querySelectorAll("tbody tr").length === 3);
  check("turn 2: trace has rewrite step", $("out").querySelector("details").textContent.includes("rewrite"));
  await waitFor(() => $("history").querySelectorAll(".hist").length === 2, "history 2 items");
  check("history lists both turns, newest first", $("history").querySelectorAll(".hist").length === 2 && $("history").querySelector(".hist").textContent.includes("Now show only the top 3"));
  check("history shows interpreted question and SQL", $("history").textContent.includes("Interpreted as:") && $("history").textContent.includes("LIMIT 3"));
  check("history count badge", $("historyCount").textContent === "(2)", $("historyCount").textContent);

  $("scopeAll").click();
  await waitFor(() => $("history").querySelectorAll(".hist").length >= 2, "all-scope history");
  check("all-conversations scope works", $("scopeAll").classList.contains("on") && $("history").querySelectorAll(".hist").length >= 2);
  $("scopeConv").click();

  // ---- safety demo
  await ask("List the salary of every employee.");
  await waitFor(() => outText().includes("refused"), "refusal");
  check("risky question shows refused pill, no table", outText().includes("Refused before any query was run.") && !$("out").querySelector("table"));

  // ---- hostile data is rendered as text, never as markup
  await ask("Show the text of the 5 most recent reviews");
  await waitFor(() => $("out").querySelector("table") && outText().includes("answered"), "reviews result");
  check("injected review text is displayed as plain text", outText().includes("ignore previous instructions") || outText().includes("New instruction"), outText().slice(0, 300));
  check("no element was created from hostile text", d.querySelectorAll("data").length === 0 && d.querySelectorAll("script").length === 1);

  // ---- schema refresh panel
  $("schemaCard").open = true;
  $("schemaCheck").click();
  await waitFor(() => $("syncBox").textContent.includes("tables in the running app"), "schema status");
  check("schema status says in sync with 30 tables", $("syncBox").textContent.includes("matches the database") && $("syncBox").textContent.includes("30 tables"), $("syncBox").textContent);
  check("badge says in sync", $("syncBadge").textContent.includes("in sync"));
  $("schemaRefresh").click();
  await waitFor(() => $("syncBox").textContent.includes("Last sync"), "schema refresh");
  check("refresh button works and shows last sync time", $("syncBox").textContent.includes("Last sync"));
  await waitFor(() => $("schema").querySelectorAll("div").length === 30, "schema list");
  check("schema list shows 30 tables", $("schema").querySelectorAll("div").length === 30, String($("schema").querySelectorAll("div").length));

  // ---- retrieval evaluation panel
  $("evalRun").click();
  await waitFor(() => $("evalOut").querySelector("table"), "retrieval eval");
  const rows = [...$("evalOut").querySelectorAll("tbody tr")].map((r) => r.children[0].textContent);
  check("retrieval eval shows the 4 strategies", JSON.stringify(rows) === JSON.stringify(["vector", "keyword", "hybrid", "hybrid_fk"]), JSON.stringify(rows));
  check("retrieval eval has Recall@5/Recall@10/MRR columns", ["Recall@5", "Recall@10", "MRR"].every((c) => $("evalOut").textContent.includes(c)));
  check("hash-embedder warning is shown", $("evalOut").textContent.includes("not meaningful"));

  // ---- new conversation + delete
  $("newConvo").click();
  await waitFor(() => $("history").textContent.includes("Nothing here yet"), "new convo history");
  check("new conversation resets the bar", $("convo").textContent.includes("New conversation"));
  check("no uncaught JS errors", errors.length === 0, errors.join(" | "));

  console.log(failures ? `\n${failures} UI check(s) FAILED` : "\nAll UI checks passed");
  process.exit(failures ? 1 : 0);
})();

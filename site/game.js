// Guilty Span. No framework and no build step.
// Traces contain model output, so every string reaches the page through textContent.

const $ = (id) => document.getElementById(id);
const SVG = "http://www.w3.org/2000/svg";
const KINDS = {
  agent: { label: "agent", about: "The whole run, start to finish" },
  model: { label: "model", about: "One call to the language model" },
  tool: { label: "tool", about: "One tool the model asked for" },
};
const small = matchMedia("(max-width: 700px)");
const calm = matchMedia("(prefers-reduced-motion: reduce)");

let cases = [];
let current; // the open case
let picked; // the span being questioned
let raw = false;
const verdicts = restore(); // case id -> accused label

/** el("p", {class: "x", onclick: f}, "text", node) */
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
  return node;
}

function svg(tag, props, ...children) {
  const node = document.createElementNS(SVG, tag);
  for (const [key, value] of Object.entries(props)) node.setAttribute(key, value);
  node.append(...children);
  return node;
}

// Progress lasts for the tab only. Storage can be blocked, and the game must not care.
function restore() {
  try { return JSON.parse(sessionStorage.getItem("verdicts")) || {}; } catch { return {}; }
}
function remember() {
  try { sessionStorage.setItem("verdicts", JSON.stringify(verdicts)); } catch { /* play on */ }
}

function duration(ms) {
  if (ms < 1) return "under 1 ms";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(1)} s`;
  return `${Math.floor(ms / 60000)} min ${Math.round((ms % 60000) / 1000)} s`;
}

// --- the line-up -----------------------------------------------------------------

/** Suspects are S1, S2... and requests H1, H2..., both in start order. The Inspector uses the same labels. */
function label(spans) {
  const counts = { S: 0, H: 0 };
  return spans.map((span) => {
    const letter = span.kind === "http" ? "H" : "S";
    return { ...span, label: `${letter}${++counts[letter]}` };
  });
}

const number = (span) => span.label.slice(1);
const css = (name) => parseFloat(getComputedStyle(document.documentElement).getPropertyValue(name));

/** Pixels above the floor for a duration: a log scale with 1 ms, 10 ms ... 10 s evenly spaced. */
function scale() {
  const room = css("--wall-height") - css("--floor-height");
  const first = 88;
  const step = (room - 42 - first) / 4;
  return (ms) => Math.min(room + 4, Math.max(74, first + step * Math.log10(Math.max(ms, 0.01))));
}

function silhouette(kind, h) {
  const legs = h - Math.min(h * 0.36, 96);
  if (kind === "agent") {
    return [
      svg("path", { d: `M20 0H44L46 11H56V16H8V11H18Z` }),
      svg("circle", { cx: 32, cy: 20, r: 11 }),
      svg("path", { d: `M20 33H44Q55 34 56 46L62 ${h - 7}H2L8 46Q9 34 20 33Z` }),
      svg("path", { d: `M14 ${h - 7}H28V${h}H10ZM36 ${h - 7}H50L54 ${h}H36Z` }),
    ];
  }
  if (kind === "tool") {
    return [
      svg("path", { d: `M19 0H45V21H37V26H60V${legs}H54V${h}H35V${legs + 6}H29V${h}H10V${legs}H4V26H27V21H19Z` }),
    ];
  }
  return [
    svg("circle", { cx: 32, cy: 13, r: 13 }),
    svg("path", { d: `M24 28H40Q57 29 57 48V${legs}Q57 ${legs + 5} 51 ${legs + 5}V${h}H35V${legs + 8}H29V${h}H13V${legs + 5}Q7 ${legs + 5} 7 ${legs}V48Q7 29 24 28Z` }),
  ];
}

function figure(kind, h, text) {
  const body = svg("g", { class: "body" }, ...silhouette(kind, h));
  const parts = [body];
  if (text) {
    const y = Math.min(48, h - 32);
    const words = svg("text", { x: 32, y: y + 21 });
    words.textContent = text;
    parts.push(svg("g", { class: "placard" }, svg("rect", { x: 12, y, width: 40, height: 28 }), words));
  }
  return svg("svg", { width: 64, height: h, viewBox: `0 0 64 ${h}`, "aria-hidden": "true", focusable: "false" }, ...parts);
}

function marker(span) {
  const text = svg("text", { x: 16, y: 20 });
  text.textContent = span.label;
  return el("button", {
    type: "button", class: "marker", id: `at-${span.label}`, "aria-pressed": "false",
    "aria-label": `Floor marker ${span.label}, web request, ${duration(span.duration_ms)}`,
    onclick: () => question(span),
  }, svg("svg", { width: 32, height: 28, viewBox: "0 0 32 28", "aria-hidden": "true" }, svg("path", { d: "M6 1H26L31 27H1Z" }), text));
}

function drawWall() {
  const px = scale();
  const base = css("--floor-height") - 16;
  $("heights").replaceChildren(...[[1, "1 ms"], [10, "10 ms"], [100, "100 ms"], [1000, "1 s"], [10000, "10 s"]].map(([ms, text]) =>
    el("li", { style: `bottom:${base + px(ms)}px` }, el("span", {}, text), el("span", {}, text))));
  if (!current) return;

  const spans = current.spans;
  const places = [];
  for (const span of spans) {
    if (span.kind !== "http") {
      const requests = spans.filter((s) => s.kind === "http" && s.parent_id === span.id);
      const kind = KINDS[span.kind].label;
      places.push(el("li", { class: "place", id: `place-${span.label}` },
        el("button", {
          type: "button", class: "suspect", id: `at-${span.label}`, "aria-pressed": "false",
          "aria-label": `Suspect ${number(span)}, ${kind}, ${shortName(span)}, ${duration(span.duration_ms)}, status ${span.status}`,
          onclick: () => question(span),
        }, figure(span.kind, Math.round(px(span.duration_ms)), number(span)),
        el("span", { class: "tag" }, el("span", { class: "kind" }, kind), el("span", { class: "ok" }, span.status))),
        requests.map(marker)));
    } else if (!spans.some((s) => s.id === span.parent_id)) {
      places.push(el("li", { class: "place empty", id: `place-${span.label}` }, marker(span)));
    }
  }
  $("lineup").style.setProperty("--count", places.length);
  $("lineup").replaceChildren(...places);
  $("scroller").scrollLeft = 0;
}

const shortName = (span) => span.name.replace(/^(execute_tool|invoke_agent|chat) /, "");

// --- opening a case ----------------------------------------------------------------

function openCase(id, focus = true) {
  current = cases.find((c) => c.id === id) || cases[0];
  picked = undefined;
  history.replaceState(null, "", `#case-${current.id}`);
  $("light").classList.remove("on");
  $("case-title").textContent = `Case ${current.id}: ${current.title}`;
  $("setting").textContent = current.setting;
  $("brief").replaceChildren(...[
    ["The agent was asked", current.question],
    ["It answered", current.answer_given],
    ["The right answer", current.answer_correct],
  ].map(([term, text]) => el("div", {}, el("dt", {}, term), el("dd", { class: text.length > 90 && "long" }, text))));
  drawWall();
  drawTable();
  drawNav();
  disarm();
  if (verdicts[current.id]) showVerdict(false);
  else {
    $("actions").hidden = false;
    setAccuse();
    desk(el("p", { class: "hint" }, "Pick a suspect to question them. You will see what went into that step and what came out."));
  }
  if (focus) {
    $("case-title").focus({ preventScroll: true });
    scrollTo({ top: 0, behavior: calm.matches ? "auto" : "smooth" });
  }
}

function drawNav() {
  $("cases").replaceChildren(...cases.map((c) => {
    const said = verdicts[c.id];
    const state = said ? (said === c.answer.label ? "solved" : "missed") : "open";
    return el("li", {}, el("button", {
      type: "button", "aria-label": `Case ${c.id}, ${c.title}, ${state}`, "aria-current": c === current && "true",
      title: c.title, onclick: () => openCase(c.id),
    }, String(c.id), said && el("span", { class: "mark", "aria-hidden": "true" }, state === "solved" ? "✓" : "✕")));
  }));
}

function drawTable() {
  $("table").replaceChildren(...current.spans.map((s) => el("tr", {},
    el("th", { scope: "row" }, s.kind === "http" ? `Marker ${s.label}` : number(s)),
    ...[s.kind === "http" ? "web request" : s.kind, s.name, `+${duration(s.start_ms)}`, duration(s.duration_ms), s.status, s.input, s.output].map((t) => el("td", {}, t)))));
}

function desk(...nodes) {
  $("desk").classList.remove("sheet");
  $("desk").replaceChildren(...nodes.filter(Boolean));
}

// --- questioning -------------------------------------------------------------------

function question(span) {
  picked = span;
  for (const node of document.querySelectorAll("#lineup [aria-pressed]")) node.setAttribute("aria-pressed", String(node.id === `at-${span.label}`));
  if (!verdicts[current.id]) { disarm(); setAccuse(); }
  drawEvidence();
  $("announce").textContent = `${heading(span)} opened`;
  if (small.matches) {
    $("desk").classList.add("sheet");
    $("desk").scrollTop = 0;
    $("desk").querySelector("h3").focus({ preventScroll: true });
  }
}

const heading = (span) => (span.kind === "http" ? `Marker ${span.label}` : `Suspect ${number(span)}`);

function closeSheet() {
  const from = picked && $(`at-${picked.label}`);
  $("desk").classList.remove("sheet");
  if (from) from.focus({ preventScroll: true });
}

function drawEvidence() {
  const span = picked;
  const facts = span.kind === "http"
    ? ["web request", duration(span.duration_ms), `status ${span.status}`]
    : [KINDS[span.kind].label, shortName(span), duration(span.duration_ms), `status ${span.status}`];
  if (span.input_tokens !== null) facts.push(`${span.input_tokens} tokens in, ${span.output_tokens} out`);
  const owner = current.spans.find((s) => s.id === span.parent_id);
  if (span.parent_id && span.kind !== "http") facts.push(owner ? `called by suspect ${number(owner)}` : `called by span ${span.parent_id}, which is not in this trace`);
  const solved = verdicts[current.id];
  const view = (value, text) => el("button", {
    type: "button", "aria-pressed": String(raw === value), onclick: () => { raw = value; redraw(); },
  }, text);
  const redraw = () => { const sheet = $("desk").classList.contains("sheet"); drawEvidence(); $("desk").classList.toggle("sheet", sheet); };

  desk(
    el("button", { type: "button", class: "close", "aria-label": "Close and return to the line-up", onclick: closeSheet }, "✕"),
    el("header", {},
      el("h3", { tabindex: "-1" }, heading(span)),
      el("p", { class: "facts" }, facts.join(", ")),
      span.kind !== "http" && el("div", { class: "views", role: "group", "aria-label": "How to show the evidence" }, view(false, "Readable"), view(true, "As recorded"))),
    span.kind === "http" ? requestEvidence(span) : el("div", { class: "evidence" },
      el("div", {}, el("h4", {}, "What went in"), el("div", { class: "scroll", tabindex: "0", role: "region", "aria-label": "What went in" }, evidence(span, "input"))),
      el("div", {}, el("h4", {}, "What came out"), el("div", { class: "scroll", tabindex: "0", role: "region", "aria-label": "What came out" }, evidence(span, "output")))),
    !solved && span.kind !== "http" && el("button", { type: "button", class: "next sheet-accuse", onclick: () => accuse(span.label) }, `Accuse suspect ${number(span)}`),
    solved && el("button", { type: "button", class: "next", onclick: () => showVerdict(true) }, "Back to the verdict"),
  );
}

function requestEvidence(span) {
  const owner = current.spans.find((s) => s.id === span.parent_id);
  return el("div", { class: "evidence" },
    el("div", {}, el("h4", {}, "What it is"),
      el("p", {}, "The web request that carried a question to the language model. Sentry records it separately from the model call."),
      el("pre", {}, span.name)),
    el("div", {}, el("h4", {}, "Who sent it"),
      el("dl", { class: "pairs" },
        el("dt", {}, "Parent span"), el("dd", {}, span.parent_id),
        el("dt", {}, "In this trace"), el("dd", {}, owner ? `Suspect ${number(owner)}` : "No span with this id"))));
}

function parse(text) {
  try { return JSON.parse(text); } catch { return undefined; }
}

function evidence(span, side) {
  const text = span[side];
  if (!text) return el("p", {}, "Nothing was recorded.");
  const data = parse(text);
  if (raw || data === undefined || data === null || typeof data !== "object") {
    return el("pre", {}, raw && data ? JSON.stringify(data, null, 2) : text);
  }
  if (span.kind === "tool") return show(data);
  const turns = Array.isArray(data) ? data : [data];
  if (side === "output" || turns.length < 2) return turns.map((t) => turn(t));
  // A model call receives the whole conversation. Show what is new, fold away the rest.
  let start = turns.length - 1;
  while (start > 0 && turns[start - 1].role === "tool") start--;
  const earlier = turns.slice(0, start);
  return [
    ...turns.slice(start).map((t) => turn(t)),
    earlier.length && el("details", { class: "turn" }, el("summary", {}, `Everything it had seen before (${earlier.length})`), earlier.map((t) => turn(t))),
  ];
}

const WHO = { system: "Its instructions", user: "The question", tool: "A tool answered", assistant: "The model said" };

function turn(message) {
  const said = typeof message.content === "string" ? message.content : message.content && JSON.stringify(message.content);
  const calls = [message.tool_calls || []].flat(); // the SDK records a single call without its list
  return el("div", { class: "turn" },
    el("b", {}, calls.length && !said ? "The model asked for" : WHO[message.role] || message.role || "Text"),
    said && el(message.role === "tool" ? "div" : "p", {}, message.role === "tool" ? show(said) : said),
    calls.map((c) => {
      const f = c.function || c;
      const args = parse(f.arguments);
      return el("div", { class: "call" }, el("code", {}, f.name), args && Object.keys(args).length ? pairs(args) : null);
    }));
}

function pairs(data) {
  const rows = Object.entries(data);
  if (!rows.length) return el("p", {}, "No arguments.");
  return el("dl", { class: "pairs" }, rows.flatMap(([key, value]) => [el("dt", {}, key.replaceAll("_", " ")), el("dd", {}, show(value))]));
}

/** Plain text, or whatever JSON the text holds. The Inspector's tools return traces, which are JSON inside JSON. */
function show(value) {
  const data = typeof value === "string" ? parse(value) : value;
  if (data === null || typeof data !== "object") return String(value);
  const items = [data].flat();
  if (items.length && items.every((item) => item?.role)) return items.map((item) => turn(item));
  if (!Array.isArray(data)) return pairs(data);
  if (items.every((item) => typeof item !== "object")) return items.join(", ") || "none";
  return items.map((item) => el("p", { class: "row" }, Object.values(item).join(", ")));
}

// --- accusing ----------------------------------------------------------------------

function setAccuse() {
  const button = $("accuse");
  const ready = picked && picked.kind !== "http";
  button.disabled = !ready;
  button.textContent = ready ? `Accuse suspect ${number(picked)}` : picked ? "A marker is not a suspect" : "Pick a suspect to accuse";
}

function disarm() {
  $("nobody").textContent = "Nobody here did it";
  delete $("nobody").dataset.sure;
}

function accuse(name) {
  verdicts[current.id] = name;
  remember();
  drawNav();
  showVerdict(true);
}

function shine(target) {
  const place = $(`place-${target}`);
  if (!place) return;
  place.classList.add("is-guilty");
  const scroller = $("scroller");
  scroller.scrollLeft = place.offsetLeft - (scroller.clientWidth - place.offsetWidth) / 2;
  const box = place.getBoundingClientRect();
  $("light").style.setProperty("--x", `${box.left + box.width / 2 - $("wall").getBoundingClientRect().left}px`);
  $("light").classList.add("on");
}

const count = (n, total) => `${n} of ${total}`;

function record(entry) {
  return el("span", { class: "dots", "aria-hidden": "true" }, Array.from({ length: entry.runs }, (_, i) => el("i", { class: i < entry.correct && "on" })));
}

function showVerdict(move) {
  const { answer } = current;
  const said = verdicts[current.id];
  const hit = said === answer.label;
  const missing = answer.label === "missing";
  const name = missing ? "" : `suspect ${answer.label.slice(1)}`;
  const title = hit
    ? (missing ? "Right. Nobody here did it." : `Right. It was ${name}.`)
    : missing ? "The guilty step is not in this line-up." : `Not ${said === "missing" ? "nobody" : `suspect ${said.slice(1)}`}. It was ${name}.`;
  $("actions").hidden = true;
  for (const node of document.querySelectorAll("#lineup [aria-pressed]")) node.setAttribute("aria-pressed", "false");
  shine(answer.light);

  const next = cases.find((c) => !verdicts[c.id]);
  desk(el("div", { class: "verdict" },
    el("div", {},
      el("h3", { class: hit ? "hit" : "miss", tabindex: "-1" }, title),
      el("p", { class: "why" }, answer.explanation),
      el("figure", {}, el("figcaption", {}, answer.quote_from), el("pre", {}, answer.quote)),
      answer.lesson && el("p", { class: "why" }, answer.lesson),
      el("button", { type: "button", class: "next", onclick: () => (next ? openCase(next.id) : showScore()) }, next ? `Open case ${next.id}` : "See the final score")),
    el("div", {},
      el("section", {}, el("h4", {}, "How guilt was proven"),
        el("p", {}, answer.proof),
        el("p", { class: "small" }, answer.planted)),
      el("section", {}, el("h4", {}, "What the AI Inspector said"),
        current.inspector.length
          ? [el("div", { class: "record" }, current.inspector.flatMap((v) => [el("span", {}, `Version ${v.version}`), record(v), el("span", {}, `${count(v.correct, v.runs)} right`)])),
            el("p", { class: "small" }, current.inspector.map((v) => v.note).filter(Boolean).join(" "))]
          : el("p", {}, "It has not worked this case yet.")),
      el("section", {}, el("h4", {}, "The trace in Sentry"),
        el("p", { class: "small" }, "Trace ", el("code", {}, current.trace_id)),
        current.screenshot && el("a", { href: current.screenshot.src }, el("img", { ...current.screenshot, loading: "lazy" })))),
  ));
  if (move) {
    $("desk").querySelector("h3").focus({ preventScroll: true });
    // Let the light close in on the wall first, then bring the verdict up if it is off screen.
    const bottom = $("desk").getBoundingClientRect().top + 160;
    if (bottom > innerHeight) $("wall").scrollIntoView({ behavior: calm.matches ? "auto" : "smooth", block: "start" });
    $("announce").textContent = `${title} ${answer.explanation}`;
  }
}

function showScore() {
  const yours = cases.filter((c) => verdicts[c.id] === c.answer.label).length;
  const versions = cases[0].inspector.map((v) => v.version);
  const text = `Guilty Span: I found ${yours} of ${cases.length} guilty spans.\n${cases.map((c) => `Case ${c.id} ${verdicts[c.id] === c.answer.label ? "solved" : "missed"}`).join(", ")}\n${location.origin}${location.pathname}`;
  const copied = el("span", { role: "status" });
  desk(el("div", { class: "score" },
    el("h3", { tabindex: "-1" }, `You found ${count(yours, cases.length)}.`),
    el("div", { class: "table-wrap" }, el("table", {},
      el("thead", {}, el("tr", {}, el("th", { scope: "col" }, "Case"), el("th", { scope: "col" }, "You"), versions.map((v) => el("th", { scope: "col" }, `Inspector ${v}`)))),
      el("tbody", {}, cases.map((c) => el("tr", {},
        el("th", { scope: "row" }, `${c.id}. ${c.title}`),
        el("td", {}, verdicts[c.id] === c.answer.label ? "Found it" : "Missed"),
        c.inspector.map((v) => el("td", {}, `${count(v.correct, v.runs)} runs`))))))),
    el("p", { class: "why" }, "You had one try at each case. The Inspector had several, so the columns are not a race. They show which kinds of mistake it can and cannot see."),
    el("button", {
      type: "button", class: "next",
      onclick: async () => {
        try { await navigator.clipboard.writeText(text); copied.textContent = " Copied."; } catch { copied.textContent = ` ${text}`; }
      },
    }, "Copy my result"), copied,
    el("p", { class: "why" }, el("button", { type: "button", class: "views-reset", onclick: () => { for (const k of Object.keys(verdicts)) delete verdicts[k]; remember(); openCase(cases[0].id); } }, "Start again"))));
  $("desk").querySelector("h3").focus({ preventScroll: true });
  $("desk").scrollIntoView({ behavior: calm.matches ? "auto" : "smooth", block: "nearest" });
}

// --- start ---------------------------------------------------------------------------

$("accuse").addEventListener("click", () => picked && accuse(picked.label));
$("nobody").addEventListener("click", (event) => {
  const button = event.currentTarget;
  if (button.dataset.sure) return accuse("missing");
  button.dataset.sure = "1";
  button.textContent = "Sure? Click again: nobody did it";
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && $("desk").classList.contains("sheet")) closeSheet();
  if ((event.key === "ArrowRight" || event.key === "ArrowLeft") && event.target.classList?.contains("suspect")) {
    const all = [...document.querySelectorAll(".suspect")];
    const next = all[all.indexOf(event.target) + (event.key === "ArrowRight" ? 1 : -1)];
    if (next) { event.preventDefault(); next.focus(); next.scrollIntoView({ inline: "center", block: "nearest" }); }
  }
});
small.addEventListener("change", () => { // a rotated phone: redraw the wall, keep the place in the case
  if (!current) return;
  drawWall();
  if (verdicts[current.id]) showVerdict(false);
  else if (picked) question(picked);
});
addEventListener("hashchange", () => { const id = Number(location.hash.slice(6)); if (id && id !== current?.id) openCase(id); });

$("legend-shapes").append(...Object.entries(KINDS).map(([kind, { label: text, about }]) => {
  const icon = figure(kind, 100);
  icon.setAttribute("width", 26);
  icon.setAttribute("height", 41);
  return el("li", {}, icon, el("span", {}, el("strong", {}, text), el("br"), about));
}));
drawWall(); // the empty wall is the loading state

try {
  const response = await fetch("data.json");
  if (!response.ok) throw new Error(response.status);
  cases = (await response.json()).cases.map((c) => {
    const spans = label(c.spans);
    const guilty = c.answer.guilty === "missing" ? "missing" : spans.find((s) => s.id === c.answer.guilty).label;
    const orphan = spans.find((s) => s.kind === "http" && !spans.some((p) => p.id === s.parent_id));
    return { ...c, spans, answer: { ...c.answer, label: guilty, light: guilty === "missing" ? orphan?.label : guilty } };
  });
  openCase(Number(location.hash.slice(6)) || cases[0].id, false);
} catch (error) {
  console.warn("data.json did not load:", error);
  $("case-title").textContent = "The case files did not load";
  $("actions").hidden = true;
  desk(el("p", { class: "hint" }, "Refresh to try again, or ", el("a", { href: "https://github.com/ayushgade06/guilty-span" }, "read the cases on GitHub"), "."));
}

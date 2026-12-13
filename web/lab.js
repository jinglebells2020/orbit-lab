// The Lab tab: paste a handout, check the plan and the wiring, walk the steps, debug, and read the report.
// Every bench action goes through the same desk as voice ("lab.command"), so readbacks and yeses work the same way.

const root = document.getElementById("lab-root");
const banner = document.getElementById("lab-banner");
let send = () => false;
let lab = null;                // the full lab from /api/lab
let version = -1;
let focus = null;
let fetching = false;
let busy = "";                 // "analyzing" while a handout is being read
let error = null;              // {text, offline}
let file = null;               // {name, type, data}
let reviewing = false;         // looking at the steps of a finished lab
const drafts = new Map();      // typed text survives a re-render
const diagrams = new Map();    // "version:step" -> svg text
const LEVELS = {problem: "Problem", warning: "Check", info: "Note", ok: "OK"};
const DEVICE_NAMES = {supply: "Power supply", generator: "Waveform generator", scope: "Oscilloscope", dmm: "Multimeter"};

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") el.className = value;
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key === "text") el.textContent = value;
    else el.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

function command(text) {
  if (!send("lab.command", {text})) flashError("The bridge is offline.");
}

async function post(path, body) {
  const response = await fetch(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  const data = await response.json().catch(() => ({error: "The bridge sent an unreadable answer."}));
  if (!response.ok) throw Object.assign(new Error(data.error || "That didn't work."), {data});
  return data;
}

function flashError(text, offline = false) {
  error = {text, offline};
  render();
}

function draftInput(id, attrs = {}) {
  const input = h(attrs.multiline ? "textarea" : "input", {...attrs, id, multiline: null});
  input.value = drafts.get(id) ?? attrs.value ?? "";
  input.addEventListener("input", () => drafts.set(id, input.value));
  return input;
}

export function initLab(options) {
  send = options.send;
}

let renderedKey = "";
export async function updateLab(state) {
  lastState = state;
  const summary = state?.bench?.lab;
  if (!summary) return;
  renderBanner(summary);
  if (focus === null) focus = summary.focus;
  else if (summary.focus !== focus) {
    focus = summary.focus;
    if (location.hash !== "#lab") location.hash = "#lab";
    requestAnimationFrame(() => document.getElementById("lab-diagram")?.scrollIntoView({behavior: "smooth", block: "start"}));
  }
  if (summary.version !== version) {
    if (fetching) return;
    fetching = true;
    let fresh = false;
    try {
      const response = await fetch("/api/lab", {cache: "no-store"});
      if (response.ok) {
        lab = await response.json();
        version = lab.summary.version;
        fresh = true;
      }
    } catch {
      // The socket reconnects and sends a new state; the next one fetches again.
    } finally {
      fetching = false;
    }
    if (fresh && lastState?.bench?.lab?.version > version) return updateLab(lastState);
  }
  const key = `${version}|${!!state.bench.pending}|${(state.bench.devices || []).join()}|${summary.analyzing}`;
  if (key !== renderedKey) {
    renderedKey = key;
    render();
  }
}

function renderBanner(summary) {
  if (!banner) return;
  const show = summary.loaded && (summary.active || summary.analyzing || summary.report === "writing");
  banner.hidden = !show;
  if (!show) return;
  const text = summary.analyzing ? "Reading your lab instructions…"
    : summary.report === "writing" ? `${summary.title}: writing the report…`
    : `${summary.title}, step ${summary.step} of ${summary.steps}: ${summary.step_title}`;
  banner.replaceChildren(h("span", {class: "lab-banner-dot"}), h("span", {}, text), h("span", {class: "lab-banner-go"}, "Open lab"));
}

let lastState;
export function render() {
  const state = lastState;
  if (!root) return;
  const focused = document.activeElement?.id;
  const children = [];
  const summary = state?.bench?.lab;
  if (busy === "analyzing" || summary?.analyzing) children.push(analyzingView());
  else if (!lab?.plan) children.push(startView());
  else if (lab.session && !lab.session.finished_at) children.push(sessionView(state));
  else if (lab.session?.finished_at && !reviewing) children.push(reportView(state));
  else if (lab.session?.finished_at) children.push(sessionView(state, true));
  else children.push(overviewView(state));
  root.replaceChildren(...children);
  if (focused) document.getElementById(focused)?.focus();
  hydrateDiagrams();
}

// --- No lab yet ---------------------------------------------------------------------------------------------
function startView() {
  const fileLabel = h("span", {class: "lab-file-name"}, file ? file.name : "PDF, photo or text file");
  const picker = h("input", {type: "file", id: "lab-file", accept: ".pdf,.png,.jpg,.jpeg,.webp,.txt,.md", class: "sr-only",
    onchange: (event) => readFile(event.target.files[0])});
  const drop = h("label", {class: "lab-drop", for: "lab-file",
    ondragover: (event) => { event.preventDefault(); event.currentTarget.classList.add("over"); },
    ondragleave: (event) => event.currentTarget.classList.remove("over"),
    ondrop: (event) => { event.preventDefault(); readFile(event.dataTransfer.files[0]); }},
    h("span", {}, file ? "Attached" : "Or attach the handout"), fileLabel,
    file ? h("button", {type: "button", class: "link", onclick: (event) => { event.preventDefault(); file = null; render(); }}, "Remove") : null);
  return h("div", {class: "lab-start"},
    h("header", {class: "view-head"}, h("h1", {}, "Paste your lab instructions"),
      h("p", {}, "I'll turn them into steps, draw how to wire everything, run the instruments with you, and write the report at the end.")),
    h("div", {class: "lab-hero"},
      draftInput("lab-text", {multiline: true, class: "lab-textarea", rows: 12, "aria-label": "Lab instructions",
        placeholder: "The objective, the circuit, the procedure, the questions…"}),
      h("div", {class: "lab-start-row"}, drop, picker,
        h("button", {type: "button", class: "lab-primary", onclick: () => analyze()}, "Read my instructions")),
      error ? h("p", {class: "lab-error", role: "alert"}, error.text,
        error.offline ? h("button", {type: "button", class: "link", onclick: () => analyze(true)}, "Use the steps without the AI") : null) : null));
}

function analyzingView() {
  return h("div", {class: "lab-start"},
    h("header", {class: "view-head"}, h("h1", {}, "Reading your instructions"),
      h("p", {}, "Working out the steps, the wiring and the values to expect. This takes up to a minute.")),
    h("div", {class: "lab-hero lab-thinking", role: "status"}, h("p", {}, "Reading…")));
}

async function readFile(picked) {
  if (!picked) return;
  if (picked.size > 12_000_000) return flashError("That file is too big. Use one under 12 megabytes.");
  if (/^text\/|\.(md|txt)$/i.test(picked.type || picked.name)) {
    drafts.set("lab-text", await picked.text());
    file = null;
  } else {
    const data = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(",")[1]);
      reader.onerror = reject;
      reader.readAsDataURL(picked);
    });
    const type = picked.type || (picked.name.toLowerCase().endsWith(".pdf") ? "application/pdf" : "image/png");
    file = {name: picked.name, type, data};
  }
  error = null;
  render();
}

async function analyze(offline = false) {
  const text = drafts.get("lab-text") ?? "";
  if (!text.trim() && !file) return flashError("Paste your lab instructions first.");
  busy = "analyzing";
  error = null;
  render();
  try {
    lab = await post("/api/lab/analyze", {text, file: offline ? null : file, offline: offline === true});
    version = lab.summary.version;
    drafts.delete("lab-text");
    file = null;
  } catch (failure) {
    error = {text: failure.message, offline: failure.data?.offline_possible};
  } finally {
    busy = "";
    render();
  }
}

// --- Plan loaded, not started ---------------------------------------------------------------------------------
function overviewView(state) {
  const plan = lab.plan;
  const devices = new Set(state?.bench?.devices ?? []);
  const roles = [...new Set([...plan.equipment.map(item => item.role), ...plan.connections.flatMap(c => [c.from_device, c.to_device])])]
    .filter(role => DEVICE_NAMES[role]);
  const count = plan.steps.length;
  return h("div", {class: "lab-overview"},
    h("header", {class: "view-head lab-head"},
      h("div", {}, h("h1", {}, plan.title), h("p", {}, plan.summary || plan.objective)),
      h("div", {class: "lab-actions"},
        h("button", {type: "button", class: "lab-primary", onclick: () => command("Start the lab")}, "Start the lab"),
        h("button", {type: "button", onclick: newLab}, "New lab"))),
    plan.warnings.length ? h("section", {class: "lab-card lab-warnings"}, h("h2", {}, "Before you start"),
      h("ul", {}, plan.warnings.map(w => h("li", {}, w)))) : null,
    h("section", {class: "lab-card lab-plan-steps"}, h("h2", {}, count === 1 ? "One step" : `${count} steps`),
      h("ol", {class: "lab-outline"}, plan.steps.map((step, i) => h("li", {},
        h("span", {class: "lab-step-at"}, `Step ${i + 1}`), h("strong", {}, step.title),
        step.goal ? h("span", {}, step.goal) : null,
        step.measure.length ? h("small", {}, ` Measure: ${step.measure.map(row => row.name).join(", ")}.`) : null)))),
    h("div", {class: "lab-grid lab-card"},
      h("section", {}, h("h2", {}, "Equipment"),
        h("ul", {class: "lab-equipment"},
          roles.map(role => h("li", {class: devices.has(role) ? "ready" : "missing"}, h("span", {}, DEVICE_NAMES[role]),
            h("small", {}, devices.has(role) ? state.bench.device_models?.[role] || "Connected" : "Not connected"))),
          plan.equipment.filter(item => !DEVICE_NAMES[item.role]).map(item => h("li", {class: "part"}, h("span", {}, item.item), h("small", {}, item.note))))),
      plan.safety.length ? h("section", {}, h("h2", {}, "Safety"), h("ul", {class: "lab-safety"}, plan.safety.map(line => h("li", {}, line)))) : h("div")),
    diagramCard(null),
    plan.questions.length ? h("section", {class: "lab-card"}, h("h2", {}, "Questions for the report"),
      h("ol", {class: "lab-questions"}, plan.questions.map(q => h("li", {}, q)))) : null);
}

function newLab() {
  if (lab?.session && !lab.session.finished_at && !confirm("Close this lab? Its record stays saved on the bridge.")) return;
  reviewing = false;
  post("/api/lab/action", {action: "clear"}).then(data => { lab = data; version = data.summary.version; render(); })
    .catch(failure => flashError(failure.message));
}

// --- During the lab ---------------------------------------------------------------------------------------
function sessionView(state, finished = false) {
  const plan = lab.plan, session = lab.session;
  const index = session.step;
  const step = plan.steps[index];
  const record = session.steps[index];
  const pending = state?.bench?.pending;
  const nav = h("ol", {class: "lab-steps"}, plan.steps.map((item, i) =>
    h("li", {class: `${session.steps[i].status}${i === index ? " current" : ""}`},
      h("button", {type: "button", onclick: () => command(`Go to lab step ${i + 1}`), disabled: finished},
        h("span", {class: "lab-step-number"}, session.steps[i].status === "done" ? "✓" : i + 1), h("span", {}, item.title)))));
  const measured = record.measured;
  const rows = step.measure.map(row => {
    const entry = measured[row.name];
    const id = `lab-value-${index}-${row.name}`;
    return h("tr", {class: entry ? (entry.ok === false ? "off" : "done") : ""},
      h("td", {}, h("strong", {}, row.name)),
      h("td", {class: "muted"}, row.expected || "—"),
      h("td", {class: "num"}, entry ? h("span", {title: entry.text || ""}, entry.display) : h("span", {class: "muted"}, "—"),
        entry && entry.error_pct !== undefined ? h("small", {class: entry.ok ? "good" : "bad"}, ` ${entry.error_pct > 0 ? "+" : ""}${entry.error_pct}%`) : null),
      h("td", {class: "lab-measure-actions"},
        row.command ? h("button", {type: "button", disabled: finished, onclick: () => command(row.command), title: row.command}, entry ? "Again" : "Measure") : null,
        h("form", {class: "lab-inline", onsubmit: (event) => { event.preventDefault(); manual(index, row.name, id); }},
          draftInput(id, {placeholder: row.unit ? `e.g. 1.2 ${row.unit === "ohm" ? "kΩ" : row.unit}` : "Type a value", "aria-label": `Value for ${row.name}`, disabled: finished}),
          h("button", {type: "submit", disabled: finished}, "Save"))));
  });
  const extra = record.extra.map(entry => h("tr", {}, h("td", {}, entry.name), h("td", {class: "muted"}, "—"), h("td", {class: "num"}, entry.display), h("td")));
  const noteId = `lab-note-${index}`;
  return h("div", {class: "lab-session"},
    h("header", {class: "view-head lab-head"},
      h("div", {}, finished ? h("p", {class: "lab-kicker"}, "Finished lab, looking back over the steps") : null, h("h1", {}, plan.title)),
      h("div", {class: "lab-actions"},
        finished ? h("button", {type: "button", onclick: () => { reviewing = false; render(); }}, "Back to the report")
          : h("button", {type: "button", onclick: () => command("Finish the lab and write the report")}, "Finish and write the report"),
        h("button", {type: "button", onclick: newLab}, "New lab"))),
    h("div", {class: "lab-layout"},
      h("nav", {class: "lab-card lab-nav", "aria-label": "Lab steps"}, nav),
      h("div", {class: "lab-main"},
        h("section", {class: "lab-card lab-step"},
          h("p", {class: "lab-kicker"}, `Step ${index + 1} of ${plan.steps.length}`),
          h("h2", {}, step.title), step.goal ? h("p", {class: "muted"}, step.goal) : null,
          step.do.length ? h("ol", {class: "lab-do"}, step.do.map((line, i) => h("li", {},
            h("label", {}, h("input", {type: "checkbox", id: `lab-do-${index}-${i}`, onchange: (event) => drafts.set(event.target.id, event.target.checked),
              checked: drafts.get(`lab-do-${index}-${i}`) || false}), h("span", {}, line))))) : null,
          step.check ? h("p", {class: "lab-check"}, h("strong", {}, "You should see: "), step.check) : null,
          step.bench.length ? h("div", {class: "lab-bench"},
            h("div", {}, h("h3", {}, "Instrument settings"), h("ul", {}, step.bench.map(line => h("li", {}, line)))),
            h("button", {type: "button", class: "lab-primary", disabled: finished || !!pending, onclick: () => command("Set up this lab step")}, "Set up this step")) : null,
          step.measure.length || extra.length ? h("div", {class: "lab-measure"},
            h("div", {class: "lab-measure-head"}, h("h3", {}, "Measurements"),
              step.measure.some(row => row.command) ? h("button", {type: "button", disabled: finished, onclick: () => command("Take this step's measurements")}, "Measure all") : null),
            h("div", {class: "table-scroll"}, h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Quantity"), h("th", {}, "Expected"), h("th", {}, "Measured"), h("th", {}, ""))),
              h("tbody", {}, rows, extra)))) : null,
          h("div", {class: "lab-notes"}, h("h3", {}, "Notes"),
            record.notes.length ? h("ul", {}, record.notes.map(note => h("li", {}, note.text))) : null,
            finished ? null : h("form", {class: "lab-inline", onsubmit: (event) => { event.preventDefault(); note(index, noteId); }},
              draftInput(noteId, {placeholder: "Add a note for the report", "aria-label": "Note"}), h("button", {type: "submit"}, "Add"))),
          finished ? null : h("div", {class: "lab-step-nav"},
            h("button", {type: "button", disabled: index === 0, onclick: () => command("Previous lab step")}, "Back"),
            h("button", {type: "button", class: "lab-primary", onclick: () => command(index + 1 === plan.steps.length ? "Finish the lab and write the report" : "Next lab step")},
              index + 1 === plan.steps.length ? "Finish and write the report" : "Next step"))),
        finished ? null : debugCard(),
        diagramCard(index + 1))));
}

function manual(index, name, id) {
  const value = (drafts.get(id) ?? "").trim();
  if (!value) return;
  post("/api/lab/action", {action: "manual", step: index + 1, name, value})
    .then(data => { drafts.delete(id); lab = data; version = data.summary.version; render(); })
    .catch(failure => flashError(failure.message));
}

function note(index, id) {
  const text = (drafts.get(id) ?? "").trim();
  if (!text) return;
  post("/api/lab/action", {action: "note", step: index + 1, text})
    .then(data => { drafts.delete(id); lab = data; version = data.summary.version; render(); })
    .catch(failure => flashError(failure.message));
}

const question = (text) => (text || "").replace(/^\s*debug (?:the )?bench\s*:?\s*/i, "").trim();

function debugCard() {
  const debug = lab.debug;
  const id = "lab-debug-question";
  const ask = (event) => {
    event.preventDefault();
    const question = (drafts.get(id) ?? "").trim();
    drafts.delete(id);
    command(question ? `Debug the bench: ${question}` : "Debug the bench");
  };
  return h("section", {class: "lab-card lab-debug"},
    h("div", {class: "lab-measure-head"}, h("h3", {}, "Something not right?"), h("small", {}, "You can also just ask out loud: “why is the output so small?”")),
    h("form", {class: "lab-inline", onsubmit: ask}, draftInput(id, {placeholder: "What do you see? e.g. channel 2 is flat"}), h("button", {type: "submit"}, "Debug")),
    debug ? h("div", {class: "lab-debug-result"},
      question(debug.question) ? h("p", {class: "muted"}, `“${question(debug.question)}”`) : null,
      h("ul", {class: "lab-findings"}, debug.findings.map(f => h("li", {class: f.level}, h("span", {class: "lab-level"}, LEVELS[f.level]), h("span", {}, f.text)))),
      debug.status === "thinking" ? h("p", {class: "lab-ai thinking"}, "The AI is looking at everything…")
        : debug.summary ? h("div", {class: "lab-ai"}, h("p", {}, debug.summary),
          debug.causes.length ? h("ol", {}, debug.causes.map(c => h("li", {}, h("strong", {}, c.cause), h("br"), h("small", {}, c.why), h("br"), h("small", {}, `Check: ${c.check}`)))) : null,
          debug.next_question ? h("p", {class: "muted"}, debug.next_question) : null)
        : debug.error ? h("p", {class: "lab-error"}, debug.error) : null,
      debug.fixes.length ? h("div", {class: "lab-fixes"}, h("ul", {}, debug.fixes.map(fix => h("li", {}, fix))),
        h("button", {type: "button", class: "lab-primary", onclick: () => command("Apply the fixes")}, "Apply fixes")) : null) : null);
}

// --- Diagram ------------------------------------------------------------------------------------------------
function diagramCard(step) {
  const key = `${version}:${step ?? "all"}`;
  return h("section", {class: "lab-card lab-diagram", id: "lab-diagram"},
    h("div", {class: "lab-measure-head"}, h("h3", {}, step ? `How to wire step ${step}` : "How to wire everything"),
      h("a", {href: `/api/lab/diagram.svg?theme=light${step ? `&step=${step}` : ""}`, target: "_blank", rel: "noopener"}, "Open full size")),
    h("div", {class: "lab-diagram-body", "data-diagram": key, "data-step": step ?? ""}, diagrams.get(key) ? null : h("p", {class: "muted"}, "Drawing…")));
}

function hydrateDiagrams() {
  for (const holder of root.querySelectorAll("[data-diagram]")) {
    const key = holder.dataset.diagram;
    if (diagrams.has(key)) {
      holder.innerHTML = diagrams.get(key);      // SVG built by the bridge with every label escaped
      continue;
    }
    const step = holder.dataset.step;
    fetch(`/api/lab/diagram.svg?theme=light${step ? `&step=${step}` : ""}`, {cache: "no-store"})
      .then(response => response.ok ? response.text() : Promise.reject())
      .then(svg => {
        diagrams.set(key, svg);
        if (diagrams.size > 24) diagrams.delete(diagrams.keys().next().value);
        for (const target of root.querySelectorAll(`[data-diagram="${CSS.escape(key)}"]`)) target.innerHTML = svg;
      })
      .catch(() => { holder.textContent = "No diagram for this lab."; });
  }
}

// --- After the lab ------------------------------------------------------------------------------------------
function reportView() {
  const report = lab.report || {};
  const plan = lab.plan;
  const head = h("header", {class: "view-head lab-head"},
    h("div", {}, h("p", {class: "lab-kicker"}, "Lab report"), h("h1", {}, plan.title)),
    h("div", {class: "lab-actions"},
      h("button", {type: "button", onclick: () => { reviewing = true; render(); }}, "Review steps"),
      h("button", {type: "button", onclick: () => command("Finish the lab and write the report")}, report.status === "writing" ? "Writing…" : "Write it again"),
      h("button", {type: "button", onclick: newLab}, "New lab")));
  if (report.status === "writing") {
    return h("div", {class: "lab-report"}, head,
      h("div", {class: "lab-hero lab-thinking", role: "status"}, h("p", {}, "Writing your report from the session record…")));
  }
  if (report.status !== "ready") {
    return h("div", {class: "lab-report"}, head, h("div", {class: "lab-card"},
      h("p", {}, report.error || "The report hasn't been written yet."),
      h("button", {type: "button", class: "lab-primary", onclick: () => command("Finish the lab and write the report")}, "Write the report")));
  }
  return h("div", {class: "lab-report"}, head,
    report.error ? h("p", {class: "lab-error lab-report-note"}, `${report.error} The written sections are left out, but every measurement is in the report.`) : null,
    h("div", {class: "lab-report-links"},
      h("a", {class: "lab-primary", href: "/api/lab/report", target: "_blank", rel: "noopener"}, "Open the report"),
      h("a", {href: "/api/lab/report?download=1", download: ""}, "Download HTML"),
      h("a", {href: "/api/lab/report?format=md&download=1", download: ""}, "Download Markdown"),
      h("span", {class: "muted"}, "To make a PDF, open the report and print it.")),
    h("iframe", {class: "lab-report-frame", src: `/api/lab/report?v=${encodeURIComponent(report.at || "")}`, title: "Lab report"}));
}

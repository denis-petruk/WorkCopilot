"use strict";
// Everything from postings, models and the résumé is added as text (textContent), never as markup.
const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};
let shownDecision = null;
let editing = ""; // a finished step opened again: "key", "resume" or "details"
let shownStep = "";
let state = null;
let lastEvents = "";

async function call(path, body, type = "application/json") {
  const options = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": type }, body: type === "application/json" ? JSON.stringify(body) : body,
  };
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Something went wrong. Try that again.");
  return data;
}

function alertOwner(text) {
  $("alert").textContent = text;
  $("alert").hidden = !text;
  if (text) $("alert").scrollIntoView({ block: "center" });
}

async function act(work) {
  alertOwner("");
  try { await work(); } catch (error) { alertOwner(error.message); }
}

const STEPS = { key: "key-step", resume: "resume-step", name: "name-step", check: "check-step", ready: "search-step" };

function render(now) {
  state = now;
  const run = state.run;
  const running = run.status === "running" || run.status === "stopping";
  $("status").textContent = state.decision ? "Your turn"
    : { idle: "Ready when you are", running: "On it", stopping: "Stopping", finished: "Done", failed: "Stopped early" }[run.status];
  $("stop").hidden = !running;
  $("stop").disabled = run.status === "stopping";
  $("chrome-state").hidden = state.chrome;
  $("outdated").hidden = !state.outdated;
  if (running || state.step !== "ready") editing = editing === "key" && !running ? "key" : "";
  showStep(running ? "" : { key: "key", resume: "resume", details: "check" }[editing] || state.step);
  $("more").hidden = running || state.step !== "ready" || editing !== "";
  renderRun(run);
  renderDecision(state.decision);
}

// Only the step that is waiting for the owner is on the page.
function showStep(step) {
  if (step === shownStep) return;
  shownStep = step;
  for (const [name, id] of Object.entries(STEPS)) $(id).hidden = name !== step;
  if (step === "check" || step === "ready") act(async () => showDetails(await call("/api/details")));
}

function edit(what) {
  editing = what;
  render(state);
}

// The typeface has old-style figures, where 0 and 1 look like letters, so small counts are words.
const WORDS = ["none", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"];
const inWords = (count) => WORDS[count] || String(count);

// One blade per job, drawn from the run's own events. A longer, wider blade got further: found, written, filled in.
// The red line is Submit, so only a job the owner sent goes below it.
const STAGE = { posting: 1, documents: 2, form: 3, submitted: 4 };
const LINE = 0.58;
let drawn = new Set();

function drawJobs(events) {
  const jobs = new Map();
  for (const { job_key: key, kind } of events) {
    if (key) jobs.set(key, Math.max(jobs.get(key) || 1, STAGE[kind] || 1));
  }
  $("frame").classList.toggle("has-jobs", jobs.size > 0); // it changes the height on a phone, so measure after
  const frame = $("frame").getBoundingClientRect();
  const width = $("blades").getBoundingClientRect().width;
  const height = frame.height;
  $("blades").setAttribute("viewBox", `0 0 ${width} ${height}`);
  const step = Math.min(64, width / Math.max(jobs.size, 1));
  const line = height * LINE;
  const next = new Set();
  $("blades").replaceChildren(...[...jobs].map(([key, stage], index) => {
    const x = step * (index + 0.5);
    const top = 16;
    const end = stage === 4 ? Math.min(height - 16, line + 128) - (width > 0.8 * frame.width ? 50 : 0) : top + (line - 12 - top) * (stage / 3);
    const half = Math.min([0, 1.2, 3, 5.5, 8][stage], step * 0.35);
    const belly = top + (end - top) * 0.62;
    const blade = document.createElementNS("http://www.w3.org/2000/svg", "path");
    blade.setAttribute("d", `M${x} ${top} Q${x + half * 0.7} ${(top + belly) / 2} ${x + half} ${belly} L${x} ${end} `
      + `L${x - half} ${belly} Q${x - half * 0.7} ${(top + belly) / 2} ${x} ${top}Z`);
    if (!drawn.has(`${key}|${stage}`)) blade.setAttribute("class", "fresh");
    next.add(`${key}|${stage}`);
    return blade;
  }));
  drawn = next;
  const sent = [...jobs.values()].filter((stage) => stage === 4).length;
  $("blades").setAttribute("aria-label", `${jobs.size} jobs worked on, ${sent} sent by you`);
  $("promise").hidden = jobs.size > 0;
  $("tally").hidden = jobs.size === 0;
}
window.addEventListener("resize", () => drawJobs(JSON.parse(lastEvents || "[]")));

function renderRun(run) {
  $("progress").hidden = run.status === "idle";
  $("run-message").textContent = run.message;
  const at = run.current;
  $("current").textContent = at ? `Right now: ${[at.title, at.company].filter(Boolean).join(" at ")}` : "";
  const { postings, submitted, skipped } = run.counts;
  $("tally").textContent = `It’s worked on ${inWords(postings)} ${postings === 1 ? "job" : "jobs"} so far. `
    + (submitted ? `You’ve sent ${inWords(submitted)}` : "You haven’t sent any yet")
    + (skipped ? `, and ${inWords(skipped)} got skipped.` : ".");
  const seen = JSON.stringify(run.events);
  if (seen === lastEvents) return;
  lastEvents = seen;
  drawJobs(run.events);
  const told = new Set(); // each job is told once, with its latest news; the blades show how far it got
  const latest = [...run.events].reverse().filter(({ job_key: key }) => !key || (!told.has(key) && told.add(key)));
  $("events").replaceChildren(...latest.map((event) => {
    const where = [event.title, event.company].filter(Boolean).join(" at ");
    const item = el("li", {}, where ? `${where}: ` : "", event.text);
    if (/^https?:\/\//i.test(event.url)) {
      item.append(" ", el("a", { href: event.url, target: "_blank", rel: "noopener noreferrer" }, "See the job"));
    }
    return item;
  }));
}

const button = (text, onclick, kind = "") => el("button", { type: "button", className: kind, onclick }, text);

function send(id, answer) {
  return act(async () => {
    for (const node of $("decision").querySelectorAll("button")) node.disabled = true;
    try {
      render(await call("/api/answer", { id, answer }));
    } catch (error) {
      for (const node of $("decision").querySelectorAll("button")) node.disabled = false;
      throw error;
    }
  });
}

let rewritten = null; // what was on screen when a rewrite was asked for

const views = {
  review(d) {
    const nodes = [el("p", {}, [d.title, d.company].filter(Boolean).join(" at ") || "Read both before they go anywhere.")];
    if (d.flags.length) {
      nodes.push(el("h3", {}, "Worth a look"), el("ul", {}, ...d.flags.map((flag) =>
        el("li", {}, el("strong", {}, `${flag.document}${flag.serious ? " (this matters)" : ""}: `), flag.text))));
    }
    const papers = [["resume", "Résumé"], ["letter", "Cover letter"]].map(([name, label]) => {
      const paper = el("div", {}, el("h3", {}, label));
      if (d.files.includes(`${name}.pdf`)) {
        paper.append(el("a", { href: `/files/${d.id}/${name}.pdf`, target: "_blank" }, `Open the PDF`));
      }
      const tags = { heading: "h4", strong: "strong", item: "li", text: "p" };
      paper.append(el("div", { className: "paper" }, ...d[name].map(([kind, words]) => el(tags[kind], {}, words))));
      return paper;
    });
    nodes.push(el("div", { className: "papers" }, ...papers));
    const rewrite = (kind) => () => {
      rewritten = { job: `${d.title}|${d.company}`, kind, text: String(d[kind]) };
      send(d.id, `rewrite_${kind}`);
    };
    if (rewritten && rewritten.job === `${d.title}|${d.company}` && rewritten.text === String(d[rewritten.kind])) {
      nodes.splice(1, 0, el("p", { className: "hint" }, "The rewrite came out the same, so this is the version you "
        + "already saw."));
    }
    rewritten = null;
    const again = d.rewrites_left > 0;
    nodes.push(
      el("div", { className: "buttons" }, button("Use both", () => send(d.id, "approve")),
        ...(again ? [button("Try the résumé again", rewrite("resume"), "quiet"),
          button("Try the letter again", rewrite("letter"), "quiet")] : []),
        button("Skip this job", () => send(d.id, "skip"), "quiet")),
      el("p", { className: "hint" }, (again ? "Trying again fixes what’s listed, or tightens the wording. " : "")
        + "Skip a job and it won’t come up again."));
    return ["Happy with these?", nodes];
  },
  handoff(d) {
    return ["Over to you: check it, then press Submit in Chrome", [
      el("p", {}, [d.title, d.company].filter(Boolean).join(" at ")),
      ...(d.still_empty.length ? [el("p", {}, "These are still empty. Fill them in yourself in Chrome:"),
        el("ul", {}, ...d.still_empty.map((name) => el("li", {}, name)))] : []),
      el("p", {}, "Go to Chrome and read every field. If it’s all true, press Submit there. This page will notice "
        + "and move on."),
      el("div", { className: "buttons" },
        button("I didn’t send this one", () => send(d.id, "not_submitted"), "quiet"),
        button("I sent it, but nothing happened here", () => send(d.id, "submitted"), "quiet"))]];
  },
};

function renderDecision(decision) {
  const id = decision ? decision.id : null;
  document.title = decision ? "(1) Your turn - WorkCopilot" : "WorkCopilot";
  if (id === shownDecision) return;
  shownDecision = id;
  $("decision").hidden = !decision;
  if (!decision) return $("decision").replaceChildren();
  const [title, nodes] = views[decision.kind](decision);
  const heading = el("h2", { id: "decision-title", tabIndex: -1 }, title);
  $("decision").replaceChildren(heading, ...nodes);
  heading.focus({ preventScroll: true });
  window.scrollTo(0, 0);
  if (window.Notification && Notification.permission === "granted") {
    new Notification("WorkCopilot needs you", { body: title, tag: "workcopilot" });
  }
}

function showAnswers(answers) {
  const rows = answers.map((answer) => {
    const text = answer.label.split(" — choose one: ")[0].replace(/[ *]+$/, "");
    const input = el("input", { value: answer.value });
    const scope = answer.scope === "any employer" ? "Used whenever an employer asks this."
      : `Only used for ${answer.scope}.`;
    const save = () => act(async () => {
      showAnswers(await call("/api/answers", { scope: answer.scope, label: answer.label, value: input.value }));
      $("saved-state").textContent = input.value.trim() ? "Changed." : "Removed.";
    });
    return el("div", {}, el("label", {}, text, input), el("p", { className: "hint" }, scope),
      button("Save", save, "quiet"));
  });
  $("answers").replaceChildren(...(rows.length ? rows : [el("p", {}, "Nothing here yet.")]));
}

$("saved-details").addEventListener("toggle", () => {
  $("saved-state").textContent = "";
  if ($("saved-details").open) act(async () => showAnswers(await call("/api/answers")));
});

// The key box is a masked text field: Chrome offers to save anything that was ever a password field.
if (!CSS.supports("-webkit-text-security", "disc")) $("key").type = "password";

// Two questions per country, and nothing picked for the owner.
function workRow(row) {
  const place = el("span", {}, row.country || "your country");
  const question = (name, before, after) => {
    const node = el("select", { name }, ...[["", "Pick one"], ["yes", "Yes"], ["no", "No"]].map(([value, text]) =>
      el("option", { value }, text)));
    node.value = row[name];
    return el("label", {}, before, name === "authorized" ? place : "", after, node);
  };
  const box = el("div", {}, question("authorized", "Are you allowed to work in ", "?"),
    question("sponsorship", "Will you need sponsorship there?", ""));
  box.dataset.country = row.country;
  return box;
}

// Another country is another question, so an answer given for the old one is taken back.
function followCountry() {
  const country = $("contacts").querySelector("[name=country]").value.trim();
  const box = $("work").firstElementChild;
  if (country === box.dataset.country) return;
  box.replaceWith(workRow({ country, authorized: "", sponsorship: "" }));
}

function tickList(id, lines) {
  $(id).replaceChildren(...lines.map((line) => {
    const box = el("input", { type: "checkbox", value: line });
    return el("label", {}, box, el("span", {}, line));
  }));
}

const list = (lines) => lines.map((line) => el("li", {}, line));
const counted = (lines, one, many) => `${lines.length} ${lines.length === 1 ? one : many}`;

function showDetails(data) {
  $("contacts").replaceChildren(...data.contacts.map((field) =>
    el("label", {}, field.label, el("input", { name: field.key, value: field.value }))));
  $("contacts").querySelector("[name=country]").addEventListener("change", followCountry);
  $("work").replaceChildren(...data.work.map(workRow));
  $("sent-box").hidden = !data.sent.length;
  tickList("sent-lines", data.sent);
  $("kept-lines").replaceChildren(...list(data.kept));
  $("sent-count").textContent = `${counted(data.sent, "line", "lines")} about your work`;
  $("kept-count").textContent = `${counted(data.kept, "line stays", "lines stay")} here`;
  $("check-button").textContent = editing ? "Save" : "Find me jobs";
  $("check-close").hidden = !editing;
  $("check-hint").hidden = !!editing;
  $("history").replaceChildren(...data.history.flatMap(([title, items]) =>
    [el("h3", {}, title), el("ul", {}, ...list(items.filter(Boolean)))]));
  $("unplaced").hidden = !data.unplaced.length;
  $("unplaced-lines").replaceChildren(...list(data.unplaced));
  if (!$("location").value) $("location").value = data.location;
}

const onSubmit = (id, work) => $(id).addEventListener("submit", (event) => {
  event.preventDefault();
  act(async () => {
    const button = event.target.querySelector("button");
    button.disabled = true;
    try { await work(); } finally { button.disabled = false; }
  });
});

const values = (root) => Object.fromEntries([...root.querySelectorAll("input, select")].map((n) => [n.name, n.value]));

function begin(more = {}) {
  if (window.Notification && Notification.permission === "default") Notification.requestPermission();
  return call("/api/begin", { title: $("title").value, location: $("location").value, ...more });
}

onSubmit("key-form", async () => {
  const key = $("key").value;
  $("key").value = "";
  const saved = await call("/api/key", { key });
  editing = "";
  render(saved);
});

onSubmit("upload-form", async () => {
  const opened = await call("/api/resume", $("file").files[0], "application/pdf");
  editing = "";
  shownStep = "";
  render(opened);
});

onSubmit("name-form", async () => render(await call("/api/name", { name: $("owner-name").value })));

onSubmit("check-form", async () => {
  const contacts = values($("contacts"));
  const work = [...$("work").children].map((row) => ({ country: row.dataset.country, ...values(row) }));
  const kept = [...$("sent-lines").querySelectorAll("input:checked")].map((box) => box.value);
  if (editing) {
    const saved = await call("/api/details", { contacts, work });
    editing = "";
    render(saved);
  } else {
    render(await begin({ contacts, work, private: kept, title: "", location: "" }));
  }
});

onSubmit("search-form", async () => render(await begin()));

$("change-details").addEventListener("click", () => edit("details"));
$("change-resume").addEventListener("click", () => edit("resume"));
$("change-key").addEventListener("click", () => edit("key"));
$("check-close").addEventListener("click", () => edit(""));

$("stop").addEventListener("click", () => act(async () => render(await call("/api/stop", {}))));

async function poll() {
  try {
    render(await call("/api/state"));
    if ($("status").dataset.lost) { delete $("status").dataset.lost; alertOwner(""); }
  } catch (error) {
    $("status").textContent = "Lost touch";
    $("status").dataset.lost = "1";
    alertOwner("Can’t reach WorkCopilot. Check that its window is still open, then use the link in it.");
  }
  setTimeout(poll, 1000);
}
poll();

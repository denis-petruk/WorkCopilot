"use strict";
// Everything from postings, models and the résumé is added as text (textContent), never as markup.
const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};
let shownDecision = null;
let profile = null;
let busy = false;
let loading = false;
let shownKey;
let lastEvents = "";

async function call(path, body, type = "application/json", extra = {}) {
  const options = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": type, ...extra }, body: type === "application/json" ? JSON.stringify(body) : body,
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

function render(state) {
  const run = state.run;
  const running = run.status === "running" || run.status === "stopping";
  $("status").textContent = state.decision ? "Your turn"
    : { idle: "Ready when you are", running: "On it", stopping: "Wrapping up", finished: "All done", failed: "Stopped early" }[run.status];
  $("stop").hidden = !running;
  $("stop").disabled = run.status === "stopping";
  if (state.key !== shownKey) { shownKey = state.key; $("key-details").open = !state.key; }
  $("key-state").textContent = {
    keychain: "Your key is saved.",
    environment: "Found your key in your settings.",
    session: "This computer has no password store, so the key is only kept until you close WorkCopilot.",
  }[state.key] || "";
  $("chrome-state").textContent = state.chrome ? ""
    : "You’ll need Google Chrome for the forms. Get it at google.com/chrome, then reload this page.";
  if (!busy) $("upload").disabled = !state.key || running;
  $("start").disabled = !state.key || !state.ready || running;
  $("start-hint").textContent = state.key && state.ready ? ""
    : state.outdated ? "Your saved profile is from an older version. Upload your résumé again."
      : "Needs your key and résumé first.";
  renderRun(run);
  renderDecision(state.decision);
  refreshSetAside(run.status, running);
  if (state.loaded && !profile && !busy) loadProfile();
}

let listedFor; // the run status the set-aside list was loaded for

function refreshSetAside(status, running) {
  if (running) {
    listedFor = undefined;
    $("set-aside").hidden = true;
  } else if (listedFor !== status) {
    listedFor = status;
    call("/api/set-aside").then(showSetAside).catch(() => { listedFor = undefined; });
  }
}

function showSetAside({ jobs }) {
  $("set-aside").hidden = !jobs.length;
  $("set-aside-list").replaceChildren(...jobs.map((job) => {
    const choose = (action) => () => act(async () => showSetAside(await call("/api/set-aside", { id: job.id, action })));
    const item = el("li", {}, el("strong", {}, [job.title, job.company].filter(Boolean).join(" at ")), `: ${job.why} `);
    if (/^https?:\/\//i.test(job.url)) {
      item.append(el("a", { href: job.url, target: "_blank", rel: "noopener noreferrer" }, "See the job"));
    }
    item.append(el("div", { className: "buttons" }, button("Bring it back", choose("again"), "quiet"),
      ...(job.ask_submitted ? [button("I sent this one", choose("submitted"), "quiet")] : [])));
    return item;
  }));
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

function send(id, value) {
  return act(async () => {
    for (const node of $("decision").querySelectorAll("button")) node.disabled = true;
    try {
      render(await call("/api/answer", { id, value }));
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
      send(d.id, { action: "revise", kind });
    };
    if (rewritten && rewritten.job === `${d.title}|${d.company}` && rewritten.text === String(d[rewritten.kind])) {
      nodes.splice(1, 0, el("p", { className: "hint" }, "The rewrite came out the same, so this is the version you "
        + "already saw. Use it, or skip this job."));
    }
    rewritten = null;
    nodes.push(
      el("div", { className: "buttons" }, button("Use both", () => send(d.id, { action: "approve" })),
        button("Try the résumé again", rewrite("resume"), "quiet"),
        button("Try the letter again", rewrite("letter"), "quiet"),
        button("Skip this job", () => send(d.id, { action: "skip" }), "quiet")),
      el("p", { className: "hint" }, "Trying again fixes what’s listed, or tightens the wording. "
        + "Skip a job and it won’t come up again unless you bring it back."));
    return ["Happy with these?", nodes];
  },
  ask(d) {
    const input = d.choices.length
      ? el("select", {}, el("option", { value: "" }, "Pick one"), ...d.choices.map((c) => el("option", { value: c }, c.charAt(0).toUpperCase() + c.slice(1))))
      : el("input", {});
    const form = el("form", { onsubmit: (event) => { event.preventDefault(); send(d.id, { answer: input.value }); } },
      el("label", {}, d.label, input), el("p", { className: "hint" }, `Only you can answer this one. ${d.note}`),
      el("div", { className: "buttons" }, el("button", {}, "That’s my answer"),
        button("Leave it blank", () => send(d.id, { answer: "" }), "quiet")));
    return ["Quick question", [form]];
  },
  pause(d) {
    return ["Chrome needs you for a second", [
      el("p", {}, d.reason === "CAPTCHA" ? "The site wants to know you’re human. That has to be you."
        : "The site is asking for something only you can do."),
      el("p", {}, "Do it in the Chrome window, then come back here."),
      el("div", { className: "buttons" }, button("Done", () => send(d.id, { done: true })),
        button("Skip this job", () => send(d.id, { done: false }), "quiet"))]];
  },
  handoff(d) {
    return ["Over to you: check it, then press Submit in Chrome", [
      el("p", {}, [d.title, d.company].filter(Boolean).join(" at ")),
      ...(d.complete?.length ? [el("p", {}, "These are still empty. Fill them in yourself in Chrome:"),
        el("ul", {}, ...d.complete.map((name) => el("li", {}, name)))] : []),
      el("p", {}, "Go to Chrome and read every field. If it’s all true, press Submit there. This page will notice "
        + "and move on."),
      el("div", { className: "buttons" },
        button("I didn’t send this one", () => send(d.id, { result: "not_submitted" }), "quiet"),
        button("I sent it, but nothing happened here", () => send(d.id, { result: "submitted" }), "quiet"))]];
  },
  select(d) {
    const rows = d.parked.map((entry) => {
      const choice = el("select", {}, el("option", { value: "" }, "Later"),
        ...(entry.resumable ? [el("option", { value: "finish" }, "Finish now")] : []),
        el("option", { value: "close" }, "Drop it"));
      choice.dataset.key = entry.job_key;
      return el("label", {}, `${entry.employer}: ${entry.reasons.join(", ")}`, choice);
    });
    const picked = (value) => rows.map((row) => row.querySelector("select"))
      .filter((s) => s.value === value).map((s) => s.dataset.key);
    return ["These aren’t finished", [...rows,
      button("Continue", () => send(d.id, { finish: picked("finish"), close: picked("close") }))]];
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

function showAnswers(data) {
  const rows = data.answers.map((answer) => {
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

function authRow(row = { country: "", authorized: "yes", sponsorship: "unknown" }) {
  const select = (name, label, options) => {
    const node = el("select", { name }, ...options.map(([value, text]) => el("option", { value }, text)));
    node.value = row[name];
    return el("label", {}, label, node);
  };
  const unchosen = row.suggested ? [["", "Pick one"]] : [];
  const box = el("div", { className: "auth" },
    el("label", {}, "Country", el("input", { name: "country", value: row.country })),
    select("authorized", "Allowed to work there?", [...unchosen, ["yes", "Yes"], ["no", "No"]]),
    select("sponsorship", "Need sponsorship?", [["unknown", "Not sure"], ["no", "No"], ["yes", "Yes"]]));
  box.append(button("Remove", () => box.remove(), "quiet"));
  if (row.suggested) {
    box.append(el("p", { className: "hint" }, "This country is from your résumé. The answers have to come from you."));
  }
  return box;
}

function showProfile(data) {
  profile = data;
  const form = $("profile-form");
  form.hidden = false;
  $("fields").replaceChildren(...data.fields.map((field) =>
    el("label", {}, field.label, el("input", { name: field.key, value: field.value }))));
  $("auths").replaceChildren(...data.work_authorizations.map(authRow));
  for (const name of ["notice_period_days", "available_from", "pronouns"]) form.elements[name].value = data[name];
  $("pending").replaceChildren(...data.pending.map((item) => {
    const choice = el("select", {}, el("option", { value: "" }, "Pick one"),
      ...item.options.map(([value, text]) => el("option", { value }, text)));
    choice.dataset.id = item.id;
    return el("label", {}, item.text, choice);
  }));
  $("history").replaceChildren(...[["Roles", data.history], ["Projects", data.projects],
    ["Education", data.education], ["Skills", [data.skills.join(", ")]]].flatMap(([title, items]) =>
    [el("h3", {}, title), el("ul", {}, ...items.filter(Boolean).map((text) => el("li", {}, text)))]));
  $("profile-state").textContent = data.ready ? "Got it." : "";
  if (!$("location").value) $("location").value = data.search.location;
}

// One load at a time: a second, late answer would overwrite what the owner is typing.
function loadProfile() {
  if (loading) return;
  loading = true;
  act(async () => showProfile(await call("/api/profile"))).finally(() => { loading = false; });
}

$("key-form").addEventListener("submit", (event) => {
  event.preventDefault();
  act(async () => {
    const key = $("key").value;
    $("key").value = "";
    render(await call("/api/key", { key }));
  });
});

// Nothing is sent to the model until the owner has seen the lines; privateLines is null until then.
// releasedLines are kept lines the owner chose to send; they are shown again before anything goes.
let releasedLines = [];

function upload(privateLines) {
  const name = $("owner-name").value.trim();
  if (!name) return $("owner-name").focus();
  act(async () => {
    busy = true;
    profile = null;
    $("profile-form").hidden = true;
    $("send-form").hidden = true;
    $("upload").disabled = true;
    $("upload").textContent = "Reading it. Give it a minute.";
    const encoded = (lines) => encodeURIComponent(JSON.stringify(lines));
    const headers = { "X-Owner-Name": encodeURIComponent(name) };  // headers: never in the address
    if (privateLines) headers["X-Private-Lines"] = encoded(privateLines);
    if (releasedLines.length) headers["X-Released-Lines"] = encoded(releasedLines);
    try {
      const state = await call("/api/resume", $("file").files[0], "application/pdf", headers);
      busy = false;
      render(state);
      if (state.review) showSend(state.review);
    } finally {
      busy = false;
      $("upload").textContent = "Read my résumé";
      $("upload").disabled = false;
    }
  });
}

function tickList(id, lines) {
  $(id).replaceChildren(...lines.map((line) => {
    const label = document.createElement("label");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.value = line;
    const text = document.createElement("span");
    text.textContent = line;
    label.append(box, text);
    return label;
  }));
}

const ticked = (id) => [...$(id).querySelectorAll("input:checked")].map((box) => box.value);

function showSend({ sent, withheld, links, replaced = [] }) {
  $("replaced-note").hidden = !replaced.length;
  $("replaced-lines").replaceChildren(...replaced.map((line) => {
    const item = document.createElement("li");
    item.textContent = line;
    return item;
  }));
  tickList("sent-lines", sent);
  tickList("withheld-lines", withheld);
  $("withheld-count").textContent =
    `${withheld.length} ${withheld.length === 1 ? "line stays" : "lines stay"} on your computer`;
  $("link-lines").replaceChildren(...links.map((link) => {
    const item = document.createElement("li");
    item.textContent = `${link} (put back on your computer; it can be sent later on)`;
    return item;
  }));
  $("send-lines").textContent = "Send these lines";
  $("send-form").hidden = false;
}

$("upload-form").addEventListener("submit", (event) => {
  event.preventDefault();
  releasedLines = [];
  upload(null);
});

$("upload-form").addEventListener("change", () => { $("send-form").hidden = true; });

$("withheld-lines").addEventListener("change", () => {
  $("send-lines").textContent = ticked("withheld-lines").length ? "Let me check again" : "Send these lines";
});

$("send-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const release = ticked("withheld-lines");
  releasedLines = releasedLines.concat(release);
  upload(release.length ? null : ticked("sent-lines"));
});

$("add-auth").addEventListener("click", () => $("auths").append(authRow()));

$("profile-form").addEventListener("submit", (event) => {
  event.preventDefault();
  act(async () => {
    const form = event.target;
    const body = {
      revision: profile.revision,
      fields: Object.fromEntries([...$("fields").querySelectorAll("input")].map((n) => [n.name, n.value])),
      work_authorizations: [...$("auths").children].map((row) => Object.fromEntries(
        [...row.querySelectorAll("input, select")].map((node) => [node.name, node.value]))),
      choices: Object.fromEntries([...$("pending").querySelectorAll("select")].map((s) => [s.dataset.id, s.value])),
    };
    for (const name of ["notice_period_days", "available_from", "pronouns"]) body[name] = form.elements[name].value;
    try {
      showProfile(await call("/api/profile", body));
    } catch (error) {
      profile = (await call("/api/profile"));
      $("profile-state").textContent = "";
      throw error;
    }
    render(await call("/api/state"));
  });
});

$("search-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (window.Notification && Notification.permission === "default") Notification.requestPermission();
  act(async () => render(await call("/api/start", { title: $("title").value, location: $("location").value })));
});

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

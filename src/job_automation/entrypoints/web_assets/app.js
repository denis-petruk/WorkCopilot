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
  if (!response.ok) throw new Error(data.error || "Something went wrong.");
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
  $("status").textContent = state.decision ? "Waiting for you"
    : { idle: "Ready", running: "Working", stopping: "Stopping", finished: "Finished", failed: "Stopped" }[run.status];
  $("stop").hidden = !running;
  $("stop").disabled = run.status === "stopping";
  if (state.key !== shownKey) { shownKey = state.key; $("key-details").open = !state.key; }
  $("key-state").textContent = {
    keychain: "Key saved in your keychain.",
    environment: "Key found in your settings file or environment.",
    session: "No keychain is available on this computer. The key is kept only until you close WorkCopilot.",
  }[state.key] || "No key yet.";
  $("chrome-state").textContent = state.chrome ? "Google Chrome: found."
    : "Google Chrome: not found. Install it from google.com/chrome, then reload this page. It is needed to fill forms.";
  if (!busy) $("upload").disabled = !state.key || running;
  $("resume").classList.toggle("waiting", !state.key);
  $("search").classList.toggle("waiting", !state.ready);
  $("start").disabled = !state.key || !state.ready || running;
  $("start-hint").textContent = state.key && state.ready ? "" : "Finish steps 1 and 2 first.";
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
      item.append(el("a", { href: job.url, target: "_blank", rel: "noopener noreferrer" }, "Posting"));
    }
    item.append(el("div", { className: "buttons" }, button("Offer it again", choose("again"), "quiet"),
      ...(job.ask_submitted ? [button("I did submit it", choose("submitted"), "quiet")] : [])));
    return item;
  }));
}

function renderRun(run) {
  $("progress").hidden = run.status === "idle";
  $("run-message").textContent = run.message;
  const at = run.current;
  $("current").textContent = at ? `Now: ${[at.title, at.company].filter(Boolean).join(" at ")}` : "";
  for (const key of ["postings", "submitted", "skipped"]) $(`count-${key}`).textContent = run.counts[key];
  const seen = JSON.stringify(run.events);
  if (seen === lastEvents) return;
  lastEvents = seen;
  $("events").replaceChildren(...[...run.events].reverse().map((event) => {
    const where = [event.title, event.company].filter(Boolean).join(" at ");
    const item = el("li", {}, where ? `${where}: ` : "", event.text);
    if (/^https?:\/\//i.test(event.url)) {
      item.append(" ", el("a", { href: event.url, target: "_blank", rel: "noopener noreferrer" }, "Posting"));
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
    const nodes = [el("p", {}, [d.title, d.company].filter(Boolean).join(" at ") || "Check both before they are used.")];
    if (d.flags.length) {
      nodes.push(el("h3", {}, "Please check"), el("ul", {}, ...d.flags.map((flag) =>
        el("li", {}, el("strong", {}, `${flag.document}${flag.serious ? " (important)" : ""}: `), flag.text))));
    }
    for (const [name, label] of [["resume", "Résumé"], ["letter", "Cover letter"]]) {
      nodes.push(el("h3", {}, label));
      if (d.files.includes(`${name}.pdf`)) {
        nodes.push(el("a", { href: `/files/${d.id}/${name}.pdf`, target: "_blank" }, `Open the ${label} PDF`));
      }
      nodes.push(el("pre", { tabIndex: 0 }, d[name].replace(/^#+ /gm, "")));
    }
    const rewrite = (kind) => () => {
      rewritten = { job: `${d.title}|${d.company}`, kind, text: d[kind] };
      send(d.id, { action: "revise", kind });
    };
    if (rewritten && rewritten.job === `${d.title}|${d.company}` && rewritten.text === d[rewritten.kind]) {
      nodes.splice(1, 0, el("p", { className: "hint" }, "The rewrite came out the same, so this is still the earlier "
        + "version. Approve it, or skip this job."));
    }
    rewritten = null;
    nodes.push(
      el("div", { className: "buttons" }, button("Approve both", () => send(d.id, { action: "approve" })),
        button("Rewrite the résumé", rewrite("resume"), "quiet"),
        button("Rewrite the cover letter", rewrite("letter"), "quiet"),
        button("Skip this job", () => send(d.id, { action: "skip" }), "quiet")),
      el("p", { className: "hint" }, "A rewrite fixes the points under Please check, or tightens the wording. "
        + "A skipped job is not offered again."));
    return ["Approve the résumé and letter", nodes];
  },
  ask(d) {
    const input = d.choices.length
      ? el("select", {}, el("option", { value: "" }, "Choose"), ...d.choices.map((c) => el("option", {}, c)))
      : el("input", {});
    const saved = d.scope === "profile" ? "It is kept in your profile."
      : d.scope === "any employer" ? "It is used for every employer that asks this; change it under Saved answers."
        : `It is saved for ${d.scope} only; change it under Saved answers.`;
    const form = el("form", { onsubmit: (event) => { event.preventDefault(); send(d.id, { answer: input.value }); } },
      el("label", {}, d.label, input), el("p", { className: "hint" }, `Only you can answer this. ${saved}`),
      el("div", { className: "buttons" }, el("button", {}, "Save answer"),
        button("Leave unanswered", () => send(d.id, { answer: "" }), "quiet")));
    return ["A question for you", [form]];
  },
  pause(d) {
    return ["Complete the check in the Chrome window", [
      el("p", {}, d.reason === "CAPTCHA" ? "The site is showing a CAPTCHA. The app never solves these."
        : "The site is asking for a check that only you can do."),
      el("p", {}, "Go to the Chrome window, complete it, then come back here."),
      el("div", { className: "buttons" }, button("I completed it", () => send(d.id, { done: true })),
        button("Skip this posting", () => send(d.id, { done: false }), "quiet"))]];
  },
  handoff(d) {
    return ["The form is filled: check it and click Submit in Chrome", [
      el("p", {}, [d.title, d.company].filter(Boolean).join(" at ")),
      ...(d.complete?.length ? [el("p", {}, "Please complete these yourself in Chrome:"),
        el("ul", {}, ...d.complete.map((name) => el("li", {}, name)))] : []),
      el("p", {}, "Read every field in the Chrome window. If it is right, click the site's Submit button there "
        + "yourself. This page moves on when it sees the confirmation."),
      el("div", { className: "buttons" },
        button("I did not submit this one", () => send(d.id, { result: "not_submitted" }), "quiet"),
        button("I clicked Submit, but this page has not noticed", () => send(d.id, { result: "submitted" }), "quiet"))]];
  },
  select(d) {
    const rows = d.parked.map((entry) => {
      const choice = el("select", {}, el("option", { value: "" }, "Leave for later"),
        ...(entry.resumable ? [el("option", { value: "finish" }, "Finish now")] : []),
        el("option", { value: "close" }, "Close for good"));
      choice.dataset.key = entry.job_key;
      return el("label", {}, `${entry.employer}: ${entry.reasons.join(", ")}`, choice);
    });
    const picked = (value) => rows.map((row) => row.querySelector("select"))
      .filter((s) => s.value === value).map((s) => s.dataset.key);
    return ["Unfinished applications", [...rows,
      button("Continue", () => send(d.id, { finish: picked("finish"), close: picked("close") }))]];
  },
};

function renderDecision(decision) {
  const id = decision ? decision.id : null;
  document.title = decision ? "(1) Needs you - WorkCopilot" : "WorkCopilot";
  if (id === shownDecision) return;
  shownDecision = id;
  $("decision").hidden = !decision;
  if (!decision) return $("decision").replaceChildren();
  const [title, nodes] = views[decision.kind](decision);
  const heading = el("h2", { id: "decision-title", tabIndex: -1 }, title);
  $("decision").replaceChildren(el("p", { className: "eyebrow" }, "Your turn"), heading, ...nodes);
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
    const scope = answer.scope === "any employer" ? "Used for every employer that asks this."
      : `Used for ${answer.scope} only.`;
    const save = () => act(async () => {
      showAnswers(await call("/api/answers", { scope: answer.scope, label: answer.label, value: input.value }));
      $("saved-state").textContent = input.value.trim() ? "Changed." : "Removed.";
    });
    return el("div", {}, el("label", {}, text, input), el("p", { className: "hint" }, scope),
      button("Save change", save, "quiet"));
  });
  $("answers").replaceChildren(...(rows.length ? rows : [el("p", {}, "Nothing saved yet.")]));
}

$("saved-details").addEventListener("toggle", () => {
  $("saved-state").textContent = "";
  if ($("saved-details").open) act(async () => showAnswers(await call("/api/answers")));
});

// A password field makes Chrome offer to save the key; a masked text field does not.
if (CSS.supports("-webkit-text-security", "disc")) {
  $("key").type = "text";
  $("key").classList.add("secret");
}

function authRow(row = { country: "", authorized: "yes", sponsorship: "unknown" }) {
  const select = (name, label, options) => {
    const node = el("select", { name }, ...options.map(([value, text]) => el("option", { value }, text)));
    node.value = row[name];
    return el("label", {}, label, node);
  };
  const unchosen = row.suggested ? [["", "Choose"]] : [];
  const box = el("div", { className: "auth" },
    el("label", {}, "Country", el("input", { name: "country", value: row.country })),
    select("authorized", "Allowed to work there", [...unchosen, ["yes", "Yes"], ["no", "No"]]),
    select("sponsorship", "Needs sponsorship", [["unknown", "Not sure"], ["no", "No"], ["yes", "Yes"]]));
  box.append(button("Remove", () => box.remove(), "quiet"));
  if (row.suggested) {
    box.append(el("p", { className: "hint" }, "Suggested from the address on your résumé. Please answer yourself."));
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
    const choice = el("select", {}, el("option", { value: "" }, "Choose"),
      ...item.options.map(([value, text]) => el("option", { value }, text)));
    choice.dataset.id = item.id;
    return el("label", {}, item.text, choice);
  }));
  $("history").replaceChildren(...[["Roles", data.history], ["Projects", data.projects],
    ["Education", data.education], ["Skills", [data.skills.join(", ")]]].flatMap(([title, items]) =>
    [el("h3", {}, title), el("ul", {}, ...items.filter(Boolean).map((text) => el("li", {}, text)))]));
  $("profile-state").textContent = data.ready ? "Confirmed." : "";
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
    $("upload").textContent = "Reading your résumé. This can take a minute.";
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
      $("upload").textContent = "Read résumé";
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
    label.append(box, ` ${line}`);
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
    `${withheld.length} lines kept on this computer, not sent. You can release any of them.`;
  $("link-lines").replaceChildren(...links.map((link) => {
    const item = document.createElement("li");
    item.textContent = `${link} (added back on this computer; later requests can carry it)`;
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
  $("send-lines").textContent = ticked("withheld-lines").length ? "Show the lines again" : "Send these lines";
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
    $("status").textContent = "Not connected";
    $("status").dataset.lost = "1";
    alertOwner("WorkCopilot is not answering. Check that its window is still open, then use the link shown there.");
  }
  setTimeout(poll, 1000);
}
poll();

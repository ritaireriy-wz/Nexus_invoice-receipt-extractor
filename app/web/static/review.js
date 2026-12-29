"use strict";

let record = JSON.parse(document.getElementById("document").textContent);
const form = document.getElementById("review");
const locked = "locked" in form.dataset;
const address = `/api/documents/${form.dataset.id}`;
const lines = document.getElementById("lines");
const saved = document.getElementById("saved");
const approve = document.getElementById("approve");
const opened = Date.now();

function addLine(line = {}) {
  const row = document.getElementById("line").content.cloneNode(true).firstElementChild;
  for (const input of row.querySelectorAll("[data-part]")) input.value = line[input.dataset.part] ?? "";
  lines.append(row);
  return row;
}
const readLines = () =>
  [...lines.rows].map((row) =>
    Object.fromEntries([...row.querySelectorAll("[data-part]")].map((i) => [i.dataset.part, i.value])),
  );

function icon(name) {
  const picture = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
  picture.setAttribute("class", "ico");
  picture.setAttribute("aria-hidden", "true");
  use.setAttribute("href", `/static/icons.svg#${name}`);
  picture.append(use);
  return picture;
}

/** Shows what depends on the values: sections, the four tax details, warnings and the button. */
function render() {
  for (const part of document.querySelectorAll("[data-only]")) {
    part.hidden = part.dataset.only !== record.doc_type;
  }
  document.getElementById("supplier-title").textContent = record.supplier_name || record.file;

  const evidence = document.getElementById("evidence");
  evidence.classList.toggle("excluded", Boolean(record.exclusion_reason));
  evidence.replaceChildren(
    ...record.evidence_parts.map((part) => {
      const box = document.createElement("div");
      const name = document.createElement("b");
      name.textContent = part.name;
      box.className = part.ok ? "ok" : "gap";
      const state = document.createElement("span");
      state.textContent = record.exclusion_reason ? "Not needed" : part.ok ? "Found" : "Missing or wrong";
      box.append(icon(part.ok ? "tick" : "cross"), name, state);
      return box;
    }),
  );

  for (const old of form.querySelectorAll(".message")) old.remove();
  for (const field of form.querySelectorAll(".flagged")) field.classList.remove("flagged");
  for (const check of record.checks) mark(check.field, check.message, check.blocks ? "blocks" : "");
  if (approve) {
    const blocked = record.checks.some((c) => c.blocks);
    const count = record.checks.length;
    approve.disabled = blocked;
    approve.textContent = blocked
      ? "Fill in the required fields to approve"
      : count
        ? `Approve with ${count} warning${count === 1 ? "" : "s"}`
        : "Approve";
  }
}

function mark(name, message, kind) {
  const field = form.querySelector(`[data-field="${name}"]`);
  if (!field) return;
  const note = document.createElement("p");
  note.className = `message ${kind}`;
  note.textContent = message;
  field.classList.add("flagged");
  field.append(note);
}

/** Saves one change at a time, in order. Approval waits for the last one. */
let pending = Promise.resolve(true);
function save(changes) {
  pending = pending.then(async () => {
    saved.textContent = "Saving";
    try {
      const response = await api(address, "PATCH", changes);
      record = await response.json();
      saved.textContent = "Changes saved";
      render();
      return true;
    } catch (error) {
      saved.textContent = "Not saved";
      render();
      if (error.fields) for (const [name, text] of Object.entries(error.fields)) mark(name, text, "wrong");
      else notify(error.message);
      return false;
    }
  });
  return pending;
}

for (const line of record.line_items) addLine(line);
if (locked) {
  render();
} else {
  form.addEventListener("submit", (event) => event.preventDefault());
  form.addEventListener("change", (event) => {
    const input = event.target;
    if (input.id === "original") {
      save(input.value === "none" ? { original_not_held: true } : { original_id: input.value, original_not_held: false });
    } else if (input.dataset.part) {
      save({ line_items: readLines() });
    } else if (input.name) {
      save({ [input.name]: input.value });
    }
  });
  form.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (button?.id === "add-line") addLine().querySelector("input").focus();
    else if (button?.classList.contains("remove")) {
      button.closest("tr").remove();
      save({ line_items: readLines() });
    } else if (button?.dataset.pick) {
      form.querySelector("#original").value = button.dataset.pick;
      save({ original_id: button.dataset.pick }).then((ok) => ok && button.closest(".suggest").remove());
    }
  });
  approve?.addEventListener("click", decide);
  addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      document.activeElement.blur();
      decide();
    }
  });
  render();
}

let deciding = false;
async function decide() {
  if (!approve || deciding) return;
  deciding = true;
  const shown = new Set(record.checks.map((c) => c.message));
  const ok = await pending;
  // A save may have just added a warning. Let the person read it before they approve.
  const read = record.checks.every((c) => shown.has(c.message));
  if (ok && read && !approve.disabled) {
    try {
      const response = await api(`${address}/approve`, "POST", {
        accept_warnings: record.checks.length > 0,
        review_seconds: Math.round((Date.now() - opened) / 1000),
      });
      const { next } = await response.json();
      location.href = next ? `/documents/${next}` : "/documents?show=review";
      return;
    } catch (error) {
      notify(error.message);
    }
  }
  deciding = false;
}

"use strict";

/** Calls the API. Throws an Error whose `fields` holds any per-field messages. */
async function api(path, method = "POST", body) {
  const options = { method, headers: {} };
  if (body instanceof FormData) {
    options.body = body;
  } else if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error("No connection. Check your internet and try again.");
  }
  if (response.status === 401 && !location.pathname.startsWith("/sign")) {
    location.href = "/sign-in";
  }
  if (response.ok) return response;
  const detail = (await response.json().catch(() => ({}))).detail;
  if (typeof detail === "string") throw new Error(detail);
  if (Array.isArray(detail)) throw new Error("Check what you entered and try again.");
  const error = new Error(
    detail ? Object.values(detail).join(" ") : "Something went wrong. Try again in a moment.",
  );
  error.fields = detail || {};
  throw error;
}

let noticeTimer;
function notify(message) {
  const notice = document.getElementById("notice");
  notice.textContent = message;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => (notice.textContent = ""), 6000);
}

function go(target) {
  if (!target) return location.reload();
  const url = new URL(target, location.href);
  // Setting the same address with a # would only scroll, so reload to show the change.
  const same = url.pathname === location.pathname && url.search === location.search;
  location.href = url.href;
  if (same) location.reload();
}

function formValues(form) {
  const values = Object.fromEntries(new FormData(form));
  for (const box of form.querySelectorAll("input[type=checkbox]")) values[box.name] = box.checked;
  for (const name of (form.dataset.lists || "").split(" ").filter(Boolean)) {
    values[name] = values[name].split("\n");
  }
  for (const name of (form.dataset.numbers || "").split(" ").filter(Boolean)) {
    values[name] = Number(values[name]);
  }
  return values;
}

async function sendForm(form, path, method, done) {
  const problem = form.querySelector(".problem");
  const button = form.querySelector("button");
  problem.hidden = true;
  button.disabled = true;
  try {
    await done(await api(path, method, formValues(form)));
  } catch (error) {
    problem.textContent = error.message;
    problem.hidden = false;
  }
  button.disabled = false;
}

for (const form of document.querySelectorAll("form[data-api]:not([data-link-form])")) {
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    sendForm(form, form.dataset.api, form.dataset.method, () => {
      const done = form.dataset.done && document.getElementById(form.dataset.done);
      if (!done) return go(form.dataset.then);
      form.hidden = true;
      done.hidden = false;
      done.focus();
    });
  });
}

const menu = document.getElementById("menu");
document.querySelector("[data-menu]")?.addEventListener("click", () => menu.showModal());
menu?.addEventListener("click", (event) => {
  // The dialog itself is only clicked through the dimmed page beside the drawer.
  if (event.target === menu || event.target.closest("[data-close-menu], a")) menu.close();
});
// Turning a tablet can bring back the full menu, so don't leave the drawer over it.
matchMedia("(min-width: 60.01rem)").addEventListener("change", (wide) => wide.matches && menu?.close());

/** Returns true on the second press. The first one only changes the button's words. */
function askTwice(button, words) {
  if (button.dataset.sure) return true;
  const label = button.textContent;
  button.dataset.sure = "1";
  button.textContent = words;
  setTimeout(() => {
    delete button.dataset.sure;
    button.textContent = label;
  }, 5000);
  return false;
}

document.addEventListener("click", async (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  try {
    if ("signOut" in button.dataset) {
      await api("/api/sign-out");
      location.href = "/sign-in";
    } else if (button.dataset.link) {
      button.disabled = true;
      showLink(button.closest("li"), await (await api(button.dataset.link)).json());
      button.disabled = false;
    } else if (button.dataset.post) {
      if (button.dataset.sureLabel && !askTwice(button, button.dataset.sureLabel)) return;
      const body = button.dataset.body ? JSON.parse(button.dataset.body) : undefined;
      button.disabled = true;
      await api(button.dataset.post, "POST", body);
      go(button.dataset.then);
    } else if (button.dataset.delete) {
      // The first press asks, the second one deletes.
      if (!askTwice(button, button.dataset.confirm || "Delete for good")) return;
      button.disabled = true;
      await api(button.dataset.delete, "DELETE");
      go(button.dataset.delete.includes("/documents/") ? "/documents" : null);
    } else if (button.dataset.export) {
      await download(button);
    } else if ("zoom" in button.dataset) {
      button.classList.toggle("zoomed");
    }
  } catch (error) {
    button.disabled = false;
    notify(error.message);
  }
});

async function download(button) {
  button.disabled = true;
  const query = new URLSearchParams(location.search);
  query.set("format", button.dataset.export);
  for (const name of ["from", "to"]) {
    if (!query.get(name)) query.set(name, document.querySelector(`.filters [name=${name}]`).value);
  }
  const response = await api(`/api/export?${query}`);
  const name = response.headers.get("Content-Disposition").match(/filename="(.+)"/)[1];
  const link = document.createElement("a");
  link.href = URL.createObjectURL(await response.blob());
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 10_000);
  button.disabled = false;
  notify(`Downloaded ${name}`);
}

for (const choice of document.querySelectorAll("select[data-role]")) {
  const before = choice.value;
  choice.addEventListener("change", async () => {
    try {
      await api(`/api/people/${choice.dataset.role}`, "PATCH", { role: choice.value });
      location.reload();
    } catch (error) {
      choice.value = before;
      notify(error.message);
    }
  });
}

/** Says what happened to an invitation, with the link to pass on when it wasn't emailed. */
function showLink(after, { message, link }) {
  document.getElementById("passed-on")?.remove();
  const note = document.createElement("div");
  note.id = "passed-on";
  note.className = "note";
  note.tabIndex = -1;
  const text = document.createElement("p");
  text.textContent = message;
  note.append(text);
  if (link) {
    const box = document.createElement("input");
    box.readOnly = true;
    box.value = link;
    box.setAttribute("aria-label", "Link");
    const copy = document.createElement("button");
    copy.type = "button";
    copy.textContent = "Copy link";
    copy.addEventListener("click", async () => {
      box.select();
      try {
        await navigator.clipboard.writeText(link);
        notify("Link copied");
      } catch {
        notify("Press Ctrl+C or Cmd+C to copy the link.");
      }
    });
    note.append(box, copy);
  }
  after.after(note);
  note.focus();
}

for (const form of document.querySelectorAll("form[data-link-form]")) {
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    sendForm(form, form.dataset.api, "POST", async (response) => {
      showLink(form, await response.json());
      form.reset();
    });
  });
}

if (document.querySelector("[data-refresh]")) setTimeout(() => location.reload(), 4000);

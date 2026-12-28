"use strict";

const drop = document.getElementById("drop");
const list = document.getElementById("uploads");
const limit = Number(drop.dataset.limit);
const names = { queued: "Queued", processing: "Reading", needs_review: "Needs review", failed: "Failed" };
const waiting = new Map();
const queue = [];
let sending = false;

for (const id of ["files", "camera"]) {
  document.getElementById(id).addEventListener("change", (event) => {
    add(event.target.files);
    event.target.value = "";
  });
}
for (const type of ["dragenter", "dragover"]) {
  drop.addEventListener(type, (event) => {
    event.preventDefault();
    drop.classList.add("over");
  });
}
for (const type of ["dragleave", "drop"]) {
  drop.addEventListener(type, (event) => {
    event.preventDefault();
    drop.classList.remove("over");
  });
}
drop.addEventListener("drop", (event) => add(event.dataTransfer.files));
addEventListener("beforeunload", (event) => {
  if (sending) event.preventDefault();
});

function add(files) {
  for (const file of files) {
    const row = document.createElement("li");
    const name = document.createElement("span");
    const state = document.createElement("span");
    name.className = "name";
    name.textContent = file.name;
    state.className = "status";
    state.textContent = "Waiting to send";
    row.append(name, state);
    list.append(row);
    if (file.size > limit * 1024 * 1024 && !file.type.startsWith("image/")) refuse(row, `This file is larger than ${limit} MB.`);
    else queue.push({ file, row });
  }
  send();
}

/** Phone photos are often too big to send, and stay readable when made smaller. */
async function fit(file) {
  if (file.size <= limit * 1024 * 1024) return file;
  const image = await createImageBitmap(file).catch(() => {
    throw new Error(`This file is larger than ${limit} MB.`);
  });
  const scale = Math.min(1, 3000 / Math.max(image.width, image.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(image.width * scale);
  canvas.height = Math.round(image.height * scale);
  canvas.getContext("2d").drawImage(image, 0, 0, canvas.width, canvas.height);
  return new Promise((done) => canvas.toBlob(done, "image/jpeg", 0.85));
}

/** One file at a time, so a weak connection only ever has one to repeat. */
async function send() {
  if (sending) return;
  sending = true;
  while (queue.length) {
    const { file, row } = queue.shift();
    row.querySelector(".status").textContent = "Sending";
    const form = new FormData();
    try {
      form.append("files", await fit(file), file.name);
      const [result] = (await (await api("/api/documents", "POST", form)).json()).files;
      if (result.error) refuse(row, result.error);
      else {
        waiting.set(result.id, row);
        show(row, result.status);
        watch();
      }
    } catch (error) {
      refuse(row, error.message);
    }
  }
  sending = false;
}

function refuse(row, message) {
  show(row, "failed");
  row.querySelector(".status").textContent = "Not uploaded";
  const why = document.createElement("span");
  why.className = "why";
  why.textContent = message;
  row.append(why);
}

function show(row, status) {
  const state = row.querySelector(".status");
  state.className = `status ${status}`;
  state.textContent = names[status] || status;
}

let timer;
function watch() {
  clearTimeout(timer);
  timer = setTimeout(async () => {
    try {
      const ids = [...waiting.keys()].slice(0, 100).join(",");
      const { documents } = await (await api(`/api/documents?ids=${ids}`, "GET")).json();
      for (const item of documents) {
        const row = waiting.get(item.id);
        show(row, item.status);
        if (item.status === "queued" || item.status === "processing") continue;
        waiting.delete(item.id);
        const link = document.createElement("a");
        link.href = `/documents/${item.id}`;
        link.textContent = item.supplier_name
          ? `${item.supplier_name}${item.total ? `, ${item.total}` : ""}`
          : item.file;
        row.querySelector(".name").replaceChildren(link);
        document.getElementById("after").hidden = false;
      }
    } catch {
      // The next check tries again.
    }
    if (waiting.size) watch();
  }, 1500);
}

// Pages work without this script. It avoids full reloads, applies filters as
// they change and runs the home page screen.

const root = document.body.dataset.path;

let sending = false;

// The second click of a double click must not send a form again, nor press what took its place.
document.addEventListener("click", (event) => {
  if (event.detail > 1 && event.target.closest("form button:not([type=button])")) event.preventDefault();
}, true);

async function loadPage(url, options) {
  if (options && sending) return null; // one change at a time
  if (options) sending = true;
  try {
    const response = await fetch(url, options);
    const page = new DOMParser().parseFromString(await response.text(), "text/html");
    if (page.querySelector("main")) return page;
    alert("Something went wrong in the app. Try again.");
    return null;
  } catch {
    alert("The app is not answering. Check your connection, or start it again if it runs on this computer.");
    return null;
  } finally {
    if (options) sending = false;
  }
}

// Replace the content, keep what is open and give the keyboard focus back to the same button,
// or to the one that took its place.
function replaceMain(page, button = document.activeElement) {
  const main = document.querySelector("main");
  const buttons = () => [...main.querySelectorAll("button")].filter((item) => item.checkVisibility());
  const name = (item) => item?.getAttribute("aria-label") || item?.textContent;
  const label = name(button);
  const place = buttons().indexOf(button);
  const open = [...main.querySelectorAll("details[open]")].map((item) => item.id);
  main.replaceChildren(...page.querySelector("main").childNodes);
  for (const id of open) if (id) document.getElementById(id)?.setAttribute("open", "");
  if (place < 0) return;
  const now = buttons();
  (now.find((item) => name(item) === label) ?? now[Math.min(place, now.length - 1)])?.focus({ preventScroll: true });
}

// Actions: replace the content, keep the scroll position and open seasons.
document.addEventListener("submit", async (event) => {
  const form = event.target;
  if (form.matches("[data-live]")) {
    event.preventDefault();
    applyFilters(form);
    return;
  }
  if (form.dataset.confirm && !confirm(form.dataset.confirm)) {
    event.preventDefault();
    return;
  }
  const main = document.querySelector("main");
  if (form.method !== "post" || !main.contains(form) || "full" in form.dataset) return;
  event.preventDefault();

  const button = event.submitter;
  const page = await loadPage(form.action, {
    method: "POST",
    body: new URLSearchParams(new FormData(form, button)),
  });
  if (!page) return;
  replaceMain(page, button);
  const sheet = main.querySelector("[data-title-id]");
  if ("seen" in form.dataset && "watched" in sheet.dataset && !("rated" in sheet.dataset)) {
    askRating(sheet.dataset.titleId, sheet.dataset.title, document.getElementById("partly"), refreshMain);
  }
});

async function refreshMain() {
  const page = await loadPage(location.href);
  if (page) replaceMain(page);
}

// Ask for a rating as soon as something is marked as watched.
const dialog = document.getElementById("ask-rating");

function askRating(id, title, hasSeasons, done) {
  const form = dialog.querySelector("form");
  const partly = dialog.querySelector("a");
  dialog.querySelector("p").textContent = title;
  partly.hidden = !hasSeasons;
  partly.href = `${root}/title/${id}#partly`; // the browser opens the fold around it
  form.onsubmit = async (event) => {
    event.preventDefault();
    event.stopPropagation();
    const rating = event.submitter.value;
    const page = await loadPage(`${root}/title/${id}/rating`, { method: "POST", body: new URLSearchParams({ rating }) });
    if (!page?.querySelector("[data-title-id]")) return; // not saved: the question stays open
    dialog.close();
    done(rating);
  };
  dialog.showModal();
}

dialog?.addEventListener("click", (event) => {
  if (event.target === dialog || event.target.closest("[data-close]")) dialog.close();
});

// Buttons on the posters
document.addEventListener("click", async (event) => {
  const button = event.target.closest(".card .marks button");
  if (!button) return;
  const card = button.closest(".card");
  if (card.querySelector("[aria-busy]")) return; // a double click would undo the first one
  const { mark } = button.dataset;
  const body = new URLSearchParams({ media_type: card.dataset.type, tmdb_id: card.dataset.id, action: mark });
  const badge = card.querySelector(".frame .mine");
  if (mark === "seen" && badge && !confirm(`Mark “${card.dataset.title}” as not watched? Your rating will be removed.`)) return;
  button.setAttribute("aria-busy", "true");
  let response;
  try {
    response = await fetch(`${root}/mark`, { method: "POST", body });
  } catch {
    // reported below, like any other failure
  }
  button.removeAttribute("aria-busy");
  if (response?.status === 401) return location.assign("/login");
  if (!response?.ok) {
    alert("Nothing was saved. Check that the app is on and that you are online.");
    return;
  }
  const state = await response.json();
  if (mark === "dismissed" && state.dismissed) {
    const near = card.nextElementSibling ?? card.previousElementSibling;
    card.remove();
    near?.querySelector("a, button")?.focus({ preventScroll: true });
    return;
  }
  for (const other of card.querySelectorAll("[data-mark]")) other.setAttribute("aria-pressed", state[other.dataset.mark]);
  if (!state.rating) badge?.remove();
  if (mark === "seen" && state.seen && !state.rating) {
    askRating(state.id, card.dataset.title, state.seasons > 1, (rating) => {
      const score = Object.assign(document.createElement("span"), { className: "score mine", title: "My rating", textContent: rating });
      card.querySelector(".frame").append(score);
      card.querySelector(".estimate")?.remove();
    });
  }
});

// Copy a link, and say so on the button for a moment.
document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-copy]");
  if (!button) return;
  try {
    await navigator.clipboard.writeText(button.dataset.copy);
    button.textContent = "Copied";
    setTimeout(() => { button.textContent = "Copy"; }, 1500);
  } catch {
    prompt("Copy this link:", button.dataset.copy);
  }
});

// Surprise me: pick among the filtered titles.
document.querySelector("[data-surprise]")?.addEventListener("click", (event) => {
  event.currentTarget.href = `${root}/surprise${location.search}`;
});

// Filters
let latest = 0;

async function applyFilters(form) {
  const query = new URLSearchParams();
  for (const [name, value] of new FormData(form)) {
    const input = form.elements[name];
    const limit = name.endsWith("_max") ? input.max : input.min;
    if (value && !(input.type === "range" && value === limit)) query.append(name, value);
  }
  const url = `${location.pathname}?${query}`;
  const results = document.getElementById("results");
  const turn = ++latest;
  results.setAttribute("aria-busy", "true");
  const page = await loadPage(url);
  if (turn !== latest) return; // a newer choice is on its way
  results.removeAttribute("aria-busy");
  if (!page) return;
  results.replaceChildren(...page.getElementById("results").childNodes);
  history.replaceState(null, "", url);
}

function showRange(range) {
  const [low, high] = range.querySelectorAll("input");
  const [from, to] = [Number(low.value), Number(high.value)];
  const [least, most] = [Number(low.min), Number(low.max)];
  const text = (value) => String(value);
  range.style.setProperty("--from", (from - least) / (most - least));
  range.style.setProperty("--to", (to - least) / (most - least));
  // Both handles at the far right: keep the lower one reachable.
  low.style.zIndex = from > (least + most) / 2 ? 2 : 0;
  range.querySelector("output").textContent =
    from === least && to === most ? "any"
      : from === to ? text(from)
        : to === most ? `${text(from)} and up`
          : from === least ? `${text(to)} and under`
            : `${text(from)} to ${text(to)}`;
}

document.querySelectorAll(".range").forEach(showRange);

document.addEventListener("input", (event) => {
  const range = event.target.closest(".range");
  if (!range) return;
  const [low, high] = range.querySelectorAll("input");
  if (Number(low.value) > Number(high.value)) {
    if (event.target === low) low.value = high.value;
    else high.value = low.value;
  }
  showRange(range);
});

document.addEventListener("change", (event) => {
  const form = event.target.closest("form[data-live]");
  if (!form) return;
  countGenres();
  applyFilters(form);
});

// Genres open downwards, under the other filters, and come into view.
function countGenres() {
  const genres = document.getElementById("genres");
  if (genres) document.querySelector("[data-count]").textContent = genres.querySelectorAll(":checked").length || "";
}
countGenres();

document.querySelector(".genres-button")?.addEventListener("click", (event) => {
  const genres = document.getElementById("genres");
  genres.hidden = !genres.hidden;
  event.currentTarget.setAttribute("aria-expanded", !genres.hidden);
  if (!genres.hidden) genres.scrollIntoView({ block: "nearest", behavior: "smooth" });
});

if (matchMedia("(max-width: 60rem)").matches) {
  document.querySelector(".panel")?.removeAttribute("open");
}

// Home page screen: the strip chooses what is projected.
document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-screen]");
  if (!button) return;
  const screen = button.closest(".screen, .switch");
  for (const article of screen.querySelectorAll("article")) article.hidden = article.id !== button.dataset.screen;
  for (const other of screen.querySelectorAll("[data-screen]")) other.setAttribute("aria-pressed", other === button);
});

// Progress of the TMDB refresh
const notice = document.querySelector("[data-progress]");
if (notice) {
  const timer = setInterval(async () => {
    let progress;
    try {
      progress = await (await fetch(`${root}/progress`)).json();
    } catch {
      return clearInterval(timer); // the app was turned off
    }
    notice.querySelector("span").textContent = `${progress.done} of ${progress.total}`;
    if (progress.running) return;
    clearInterval(timer);
    notice.innerHTML = progress.error
      ? `The update stopped. <a href="${root}/settings">See why</a>`
      : 'Titles are up to date. <a href="">Show</a>';
  }, 1500);
}

// Coffre: read the line chart at the pointer, or with the arrow keys.
const money = new Intl.NumberFormat("en-GB", { style: "currency", currency: "EUR", maximumFractionDigits: 0 });

function readChart(plot, index) {
  const points = JSON.parse(plot.closest("[data-points]").dataset.points);
  const point = points[Math.max(0, Math.min(points.length - 1, index))];
  const cursor = plot.querySelector(".cursor");
  const tip = plot.querySelector(".tip");
  plot.dataset.index = points.indexOf(point);
  cursor.style.left = `${point.x}%`;
  cursor.style.setProperty("--y", `${point.y}%`);
  const [value, day, putIn] = tip.children;
  value.textContent = money.format(point.value);
  day.textContent = new Date(`${point.day}T12:00`).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
  putIn.textContent = `${money.format(point.put_in)} invested`;
  plot.setAttribute("aria-valuenow", plot.dataset.index);
  plot.setAttribute("aria-valuetext", [...tip.children].map((part) => part.textContent).join(", "));
  tip.style.left = `${point.x}%`;
  tip.style.translate = point.x > 50 ? "calc(-100% - 1rem)" : "1rem";
  cursor.hidden = tip.hidden = false;
}

for (const plot of document.querySelectorAll(".plot")) {
  const points = JSON.parse(plot.closest("[data-points]").dataset.points);
  const hide = () => { plot.querySelector(".cursor").hidden = plot.querySelector(".tip").hidden = true; };
  const follow = (event) => {
    const frame = plot.getBoundingClientRect();
    const x = (event.clientX - frame.left) / frame.width * 100;
    let nearest = 0;
    points.forEach((point, index) => { if (Math.abs(point.x - x) < Math.abs(points[nearest].x - x)) nearest = index; });
    readChart(plot, nearest);
  };
  plot.addEventListener("pointermove", follow);
  plot.addEventListener("pointerdown", follow);
  // A finger leaves the chart as soon as it is lifted: keep what it pointed at.
  plot.addEventListener("pointerleave", (event) => { if (event.pointerType === "mouse") hide(); });
  plot.addEventListener("pointercancel", hide);
  plot.addEventListener("blur", hide);
  plot.addEventListener("focus", () => { if (plot.matches(":focus-visible")) readChart(plot, points.length - 1); });
  plot.addEventListener("keydown", (event) => {
    const move = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (move) readChart(plot, Number(plot.dataset.index ?? points.length - 1) + move);
  });
}

// Coffre: sort a table by the column that is clicked.
for (const table of document.querySelectorAll("[data-sort]")) {
  const heads = [...table.tHead.rows[0].cells];
  heads.forEach((head, column) => {
    const button = Object.assign(document.createElement("button"), { type: "button", className: "sorter", textContent: head.textContent });
    head.replaceChildren(button);
    button.addEventListener("click", () => {
      const words = column === 0;
      const down = head.ariaSort ? head.ariaSort === "ascending" : !words;
      const key = (row) => row.cells[column].dataset.key;
      const rows = [...table.tBodies[0].rows].sort((a, b) =>
        (words ? key(a).localeCompare(key(b)) : key(a) - key(b)) * (down ? -1 : 1));
      heads.forEach((other) => other.removeAttribute("aria-sort"));
      head.setAttribute("aria-sort", down ? "descending" : "ascending");
      table.tBodies[0].append(...rows);
    });
  });
}

// Coffre: change the cash flow from its drawing. The server draws it again after each change.
function editLine(item) {
  const box = document.querySelector(".flow-edit");
  const form = box.querySelector("form");
  const { edit, section = "", label = "", amount = "" } = item.dataset;
  const planned = edit.endsWith("/monthly");
  const problem = form.querySelector("[role=alert]");
  form.action = edit;
  form.section.value = section;
  form.label.value = label;
  form.amount.value = amount;
  for (const own of form.querySelectorAll("[data-own]")) own.hidden = planned;
  form.section.required = form.label.required = form.amount.required = !planned;
  form.querySelector("[data-plan]").hidden = !planned;
  form.querySelector("[data-delete]").hidden = planned || !label;
  form.querySelector("h3").textContent = label || (section ? `Add to ${section}` : "Add an expense");
  problem.hidden = true;
  box.showModal();
  if (matchMedia("(min-width: 45.01rem)").matches) {
    const spot = item.getBoundingClientRect();
    const place = (start, size, room) => `${Math.max(16, Math.min(start, room - size - 16))}px`;
    box.style.left = place(spot.left, box.offsetWidth, innerWidth);
    box.style.top = place(spot.top, box.offsetHeight, innerHeight);
  }
  const first = label ? form.amount : section ? form.label : form.section;
  first.focus();
  first.select();
  form.onsubmit = async (event) => {
    event.preventDefault();
    event.stopPropagation();
    const erase = "delete" in (event.submitter?.dataset ?? {});
    const page = await loadPage(erase ? `${edit}/delete` : edit, { method: "POST", body: new URLSearchParams(new FormData(form)) });
    if (!page) return;
    const drawn = page.getElementById("cash-flow");
    if (!drawn) {
      problem.textContent = page.querySelector("h1")?.textContent || "Nothing was saved.";
      problem.hidden = false;
      return;
    }
    box.close();
    document.getElementById("cash-flow").replaceChildren(...drawn.childNodes);
    document.querySelector(".worth")?.replaceWith(page.querySelector(".worth"));
    const items = [...document.querySelectorAll("#cash-flow :is([role=button], button)")].filter((other) => other.checkVisibility());
    (items.find((other) => other.dataset.edit === edit && (label || other.dataset.section === section)) ?? items[0])
      ?.focus({ preventScroll: true });
  };
}

document.addEventListener("click", (event) => {
  const item = event.target.closest("#cash-flow [data-edit]");
  if (item) editLine(item);
  const box = event.target.closest(".flow-edit");
  if (box && (event.target === box || event.target.closest("[data-close]"))) box.close();
});

document.addEventListener("keydown", (event) => {
  const item = event.target.closest("#cash-flow [role=button]");
  if (!item || (event.key !== "Enter" && event.key !== " ")) return;
  event.preventDefault();
  editLine(item);
});

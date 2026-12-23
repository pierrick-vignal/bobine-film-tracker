// Pages work without this script. It avoids full reloads, applies filters as
// they change and runs the home page screen.

const root = document.body.dataset.path;

async function loadPage(url, options) {
  try {
    const response = await fetch(url, options);
    return new DOMParser().parseFromString(await response.text(), "text/html");
  } catch {
    alert("The app is off. Start it again from the desktop shortcut.");
    return null;
  }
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
  const label = button?.getAttribute("aria-label") || button?.textContent;
  const open = [...main.querySelectorAll("details[open]")].map((item) => item.id);
  const page = await loadPage(form.action, {
    method: "POST",
    body: new URLSearchParams(new FormData(form, button)),
  });
  if (!page) return;
  main.replaceChildren(...page.querySelector("main").childNodes);
  const sheet = main.querySelector("[data-title-id]");
  if ("seen" in form.dataset && "watched" in sheet.dataset && !("rated" in sheet.dataset)) {
    askRating(sheet.dataset.titleId, sheet.dataset.title, refreshMain);
  }
  for (const id of open) if (id) document.getElementById(id)?.setAttribute("open", "");
  // Give the keyboard focus back to the same button when it still exists.
  [...main.querySelectorAll("button")]
    .find((item) => (item.getAttribute("aria-label") || item.textContent) === label)
    ?.focus({ preventScroll: true });
});

async function refreshMain() {
  const page = await loadPage(location.href);
  if (page) document.querySelector("main").replaceChildren(...page.querySelector("main").childNodes);
}

// Ask for a rating as soon as something is marked as watched.
const dialog = document.getElementById("ask-rating");

function askRating(id, title, done) {
  const form = dialog.querySelector("form");
  dialog.querySelector("p").textContent = title;
  form.onsubmit = async (event) => {
    event.preventDefault();
    event.stopPropagation();
    const rating = event.submitter.value;
    await loadPage(`${root}/title/${id}/rating`, { method: "POST", body: new URLSearchParams({ rating }) });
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
  const button = event.target.closest(".marks button");
  if (!button) return;
  const card = button.closest(".card");
  const body = new URLSearchParams({ media_type: card.dataset.type, tmdb_id: card.dataset.id });
  const { mark } = button.dataset;
  const badge = card.querySelector(".frame .mine");
  if (mark === "seen" && badge && !confirm(`Mark “${card.dataset.title}” as not watched? Your rating will be removed.`)) return;
  if (mark) body.set("action", mark);
  button.setAttribute("aria-busy", "true");
  let response;
  try {
    response = await fetch(mark ? `${root}/mark` : `${root}/dismiss`, { method: "POST", body });
  } catch {
    // reported below, like any other failure
  }
  button.removeAttribute("aria-busy");
  if (!response?.ok) {
    alert("Nothing was saved. Check that the app is on and that you are online.");
    return;
  }
  if (!mark) {
    card.remove();
    return;
  }
  const state = await response.json();
  for (const other of card.querySelectorAll("[data-mark]")) other.setAttribute("aria-pressed", state[other.dataset.mark]);
  if (!state.rating) badge?.remove();
  if (mark === "seen" && state.seen && !state.rating) {
    askRating(state.id, card.dataset.title, (rating) => {
      const score = Object.assign(document.createElement("span"), { className: "score mine", title: "My rating", textContent: rating });
      card.querySelector(".frame").append(score);
      card.querySelector(".estimate")?.remove();
    });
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
  const screen = button.closest(".screen");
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

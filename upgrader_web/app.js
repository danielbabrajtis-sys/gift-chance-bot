const tg = window.Telegram?.WebApp;
tg?.ready();
tg?.expand();

const $ = id => document.getElementById(id);
const initData = tg?.initData || "";
let state = null;
let selected = [];
let confirmed = false;
let busy = false;

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function api(path, method = "GET", body = null) {
  const response = await fetch(path, {
    method,
    headers: {
      "X-Telegram-Init-Data": initData,
      "Content-Type": "application/json"
    },
    body: body ? JSON.stringify(body) : undefined
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Ошибка запроса");
  return data;
}

function renderCells() {
  $("cells").innerHTML = Array.from({ length: 10 }, (_, index) => {
    const chosen = selected.includes(index);
    return `<button class="cell ${chosen ? "chosen" : ""}" data-cell="${index}" ${confirmed || busy ? "disabled" : ""} aria-pressed="${chosen}">
      <span class="cell-number">${String(index + 1).padStart(2, "0")}</span>
      <span class="cell-mark">${chosen ? "✓" : "＋"}</span>
      <span class="cell-label">${chosen ? "ЗЕЛЁНАЯ" : "КЛЕТКА"}</span>
    </button>`;
  }).join("");

  document.querySelectorAll(".cell").forEach(button => {
    button.addEventListener("click", () => {
      if (confirmed || busy) return;
      const index = Number(button.dataset.cell);
      if (selected.includes(index)) {
        selected = selected.filter(item => item !== index);
      } else if (selected.length < 2) {
        selected = [...selected, index];
      }
      renderCells();
      updateControls();
    });
  });
}

function updateControls() {
  $("selectionHelp").textContent = confirmed
    ? "Зелёные клетки зафиксированы. Теперь запускай рулетку!"
    : `Выбрано: ${selected.length} из 2`;

  $("confirm").disabled = selected.length !== 2 || busy || confirmed;
  $("spin").disabled = !confirmed || busy || !state || state.tickets < 1;
  $("tickets").textContent = state ? state.tickets : "—";
  $("referrals").textContent = state ? state.referrals : "—";
  $("chance").textContent = state ? `${Math.round(state.winChance * 100)}%` : "—";
  $("disabledNotice").classList.toggle("hidden", !state || state.enabled);
  if (state && !state.enabled) $("disabledNotice").classList.remove("hidden");
}

async function animateToCell(target, won) {
  const cells = [...document.querySelectorAll(".cell")];
  const start = cells.findIndex(cell => cell.classList.contains("active"));
  const first = start < 0 ? 0 : start;
  const steps = 22 + ((target - first + 10) % 10);
  for (let step = 0; step <= steps; step++) {
    const index = (first + step) % 10;
    cells.forEach(cell => cell.classList.remove("active"));
    cells[index]?.classList.add("active");
    const delay = step < steps - 6 ? 55 : 75 + (step - (steps - 6)) * 55;
    await sleep(delay);
  }
  cells.forEach(cell => cell.classList.remove("active"));
  cells[target]?.classList.add("landed");
  cells[target]?.classList.add(won ? "win-cell" : "lose-cell");
}

async function load() {
  try {
    state = await api("/api/state");
    $("user").textContent = state.user?.name || "Игрок";
    updateControls();
  } catch (error) {
    $("user").textContent = "Открой через Telegram";
    $("result").classList.remove("hidden");
    $("result").textContent = error.message;
    $("confirm").disabled = true;
  }
}

$("confirm").addEventListener("click", () => {
  if (selected.length !== 2 || busy) return;
  confirmed = true;
  renderCells();
  $("confirm").classList.add("hidden");
  $("spin").classList.remove("hidden");
  updateControls();
});

$("spin").addEventListener("click", async () => {
  if (!confirmed || busy || !state || state.tickets < 1) return;
  busy = true;
  $("spin").disabled = true;
  $("spin").textContent = "РУЛЕТКА КРУТИТСЯ…";
  $("result").classList.add("hidden");
  renderCells();

  try {
    const result = await api("/api/spin", "POST", { green_cells: selected });
    await animateToCell(result.cell, result.won);
    state.tickets = result.tickets;
    state.referrals = result.referrals;
    state.activeReferrals = result.activeReferrals;
    updateControls();

    $("result").className = "result " + (result.won ? "success" : "failure");
    $("result").textContent = result.won
      ? `🎉 ПОБЕДА! ${result.gift}`
      : "😿 В этот раз без подарка. Не расстраивайся — попробуй ещё раз!";
    $("result").classList.remove("hidden");
    $("spin").classList.add("hidden");
    $("again").classList.remove("hidden");
  } catch (error) {
    $("result").className = "result failure";
    $("result").textContent = error.message;
    $("result").classList.remove("hidden");
    $("spin").textContent = "🎰 КРУТИТЬ РУЛЕТКУ · 1 БИЛЕТ";
    renderCells();
  } finally {
    busy = false;
    updateControls();
  }
});

$("again").addEventListener("click", () => {
  selected = [];
  confirmed = false;
  $("again").classList.add("hidden");
  $("spin").classList.add("hidden");
  $("confirm").classList.remove("hidden");
  $("spin").textContent = "🎰 КРУТИТЬ РУЛЕТКУ · 1 БИЛЕТ";
  $("result").classList.add("hidden");
  renderCells();
  updateControls();
});

renderCells();
load();
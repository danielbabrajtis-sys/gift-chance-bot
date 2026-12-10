// Gift Chance roulette build 2026-12-10-5
const tg = window.Telegram?.WebApp;
tg?.ready();
tg?.expand();

const $ = id => document.getElementById(id);
const initData = tg?.initData || "";
let state = null;
let selected = [];
let confirmed = false;
let spinning = false;

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function api(path, method = "GET", body = null) {
  const headers = {
    "X-Telegram-Init-Data": initData,
    "Accept": "application/json"
  };
  const options = { method, headers, cache: "no-store" };
  if (body !== null && body !== undefined) {
    headers["Content-Type"] = "application/json; charset=utf-8";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Не удалось выполнить запрос.");
  return data;
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, ch => ({
    "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"
  })[ch]);
}

function renderCells() {
  $("cells").innerHTML = Array.from({ length: 10 }, (_, index) => {
    const chosen = selected.includes(index);
    return `<button class="cell ${chosen ? "chosen" : ""}" data-cell="${index}" ${confirmed || spinning ? "disabled" : ""} aria-pressed="${chosen}">
      <span class="cell-number">${String(index + 1).padStart(2, "0")}</span>
      <span class="cell-mark">${chosen ? "✓" : "＋"}</span>
      <span class="cell-label">${chosen ? "ЗЕЛЁНАЯ" : "КЛЕТКА"}</span>
    </button>`;
  }).join("");

  document.querySelectorAll(".cell").forEach(button => {
    button.addEventListener("click", () => {
      if (confirmed || spinning) return;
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
    ? "Клетки зафиксированы. Теперь запускай рулетку!"
    : `Выбрано: ${selected.length} из 2`;
  $("confirm").disabled = selected.length !== 2 || confirmed || spinning;
  $("spin").disabled = !confirmed || spinning || !state || state.tickets < 1;
  $("tickets").textContent = state ? state.tickets : "—";
  $("chance").textContent = state ? state.winChance + "%" : "—";
}

function renderHistory(items) {
  $("history").innerHTML = items.length ? items.map(item => {
    const date = new Date(item.date);
    const dateText = Number.isNaN(date.getTime()) ? item.date : date.toLocaleString("ru-RU");
    const cellText = Number.isInteger(item.cell) ? ` · клетка ${item.cell + 1}` : "";
    return `<div class="history-item">
      <div>
        <strong>${item.won ? "🎁 " + escapeHtml(item.giftName) : "🌙 Без выигрыша"}</strong>
        <small>${escapeHtml(dateText)}${cellText}</small>
      </div>
      <span class="${item.won ? "win" : "lose"}">${item.won ? "ПОБЕДА" : "МИМО"}</span>
    </div>`;
  }).join("") : '<p class="empty">История пока пуста</p>';
}

async function load() {
  try {
    state = await api("/api/roulette/state");
    $("tickets").textContent = state.tickets;
    $("chance").textContent = state.winChance + "%";
    $("status").textContent = state.tickets < 1
      ? "Билеты закончились. Приглашай друзей командой /invite."
      : "Выбери две клетки, подтверди и крути!";
    renderHistory(state.history || []);
    updateControls();
  } catch (error) {
    $("status").textContent = error.message;
    $("confirm").disabled = true;
    $("spin").disabled = true;
  }
}

async function animateToCell(target, won) {
  const cells = [...document.querySelectorAll(".cell")];
  const steps = 20 + target;
  for (let step = 0; step <= steps; step++) {
    const index = step % 10;
    cells.forEach(cell => cell.classList.remove("active"));
    cells[index]?.classList.add("active");
    const delay = step < steps - 6 ? 55 : 75 + (step - (steps - 6)) * 55;
    await sleep(delay);
  }
  cells.forEach(cell => cell.classList.remove("active"));
  cells[target]?.classList.add("landed");
  cells[target]?.classList.add(won ? "win-cell" : "lose-cell");
}

function showResult(data) {
  $("result").classList.remove("hidden");
  $("result").className = "result " + (data.won ? "success" : "failure");
  $("resultIcon").textContent = data.won ? "🎉" : "😿";
  $("resultTitle").textContent = data.won ? "Поздравляем!" : "В этот раз мимо";
  $("resultText").textContent = data.won
    ? "Тебе выпал подарок: " + data.giftName
    : "Подарок не выпал. Не расстраивайся — попробуешь ещё раз!";
}

async function spin() {
  if (spinning || !confirmed || !state || state.tickets < 1) return;
  spinning = true;
  $("spin").disabled = true;
  $("spin").textContent = "РУЛЕТКА КРУТИТСЯ…";
  $("status").textContent = "Сервер определяет результат…";
  $("result").classList.add("hidden");
  renderCells();

  try {
    // Send the two chosen cells in the URL: Telegram Android WebView
    // has been observed dropping fetch POST bodies (Content-Length: 0).
    const selection = encodeURIComponent(selected.join(","));
    const data = await api(`/api/roulette/spin/${selection}`, "POST");
    await animateToCell(data.cell, data.won);
    state.tickets = data.tickets;
    showResult(data);
    $("spin").classList.add("hidden");
    $("again").classList.remove("hidden");
    $("status").textContent = data.tickets > 0
      ? "Можешь попробовать ещё раз."
      : "Билеты закончились. Приглашай друзей!";
    await load();
  } catch (error) {
    $("status").textContent = error.message;
    $("spin").textContent = "🎡 КРУТИТЬ ЗА 1 БИЛЕТ";
    renderCells();
  } finally {
    spinning = false;
    updateControls();
  }
}

$("confirm").addEventListener("click", () => {
  if (selected.length !== 2 || spinning) return;
  confirmed = true;
  renderCells();
  $("confirm").classList.add("hidden");
  $("spin").classList.remove("hidden");
  updateControls();
});

$("spin").addEventListener("click", spin);

$("again").addEventListener("click", () => {
  selected = [];
  confirmed = false;
  $("again").classList.add("hidden");
  $("spin").classList.add("hidden");
  $("confirm").classList.remove("hidden");
  $("spin").textContent = "🎡 КРУТИТЬ ЗА 1 БИЛЕТ";
  $("result").classList.add("hidden");
  renderCells();
  updateControls();
});

renderCells();
load();
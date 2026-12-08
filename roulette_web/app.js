const tg = window.Telegram?.WebApp;
tg?.ready();
tg?.expand();
const $ = id => document.getElementById(id);
const initData = tg?.initData || "";
let spinning = false;
let currentRotation = 0;

async function api(path, method = "GET") {
  const response = await fetch(path, {
    method,
    headers: { "X-Telegram-Init-Data": initData, "Content-Type": "application/json" }
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Не удалось выполнить запрос.");
  return data;
}

function renderHistory(items) {
  $("history").innerHTML = items.length ? items.map(item => {
    const date = new Date(item.date);
    const dateText = Number.isNaN(date.getTime()) ? item.date : date.toLocaleString("ru-RU");
    return `<div class="history-item">
      <div><strong>${item.won ? "🎁 " + escapeHtml(item.giftName) : "🌙 Без выигрыша"}</strong><small>${escapeHtml(dateText)}</small></div>
      <span class="${item.won ? "win" : "lose"}">${item.won ? "ПОБЕДА" : "МИМО"}</span>
    </div>`;
  }).join("") : '<p class="empty">История пока пуста</p>';
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, ch => ({
    "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"
  })[ch]);
}

async function load() {
  try {
    const state = await api("/api/roulette/state");
    $("tickets").textContent = state.tickets;
    $("chance").textContent = state.winChance + "%";
    $("spin").disabled = state.tickets < 1;
    $("spin").textContent = state.tickets < 1 ? "НЕТ БИЛЕТОВ" : "КРУТИТЬ ЗА 1 БИЛЕТ";
    $("status").textContent = state.tickets < 1 ? "Пригласи друзей, чтобы получить билеты." : "Готов к прокрутке!";
    renderHistory(state.history);
  } catch (error) {
    $("status").textContent = error.message;
    $("spin").disabled = true;
    $("spin").textContent = "НЕДОСТУПНО";
  }
}

function showResult(data) {
  $("result").classList.remove("hidden");
  $("resultIcon").textContent = data.won ? "🎉" : "🌙";
  $("resultTitle").textContent = data.won ? "Поздравляем!" : "В этот раз мимо";
  $("resultText").textContent = data.won
    ? "Тебе выпал подарок: " + data.giftName
    : "Подарок не выпал. Не расстраивайся — попробуешь ещё раз!";
}

async function spin() {
  if (spinning) return;
  spinning = true;
  $("spin").disabled = true;
  $("spin").textContent = "РУЛЕТКА КРУТИТСЯ…";
  $("status").textContent = "Определяем результат…";
  $("result").classList.add("hidden");

  try {
    // The server chooses and stores the result before the animation begins.
    const data = await api("/api/roulette/spin", "POST");
    const segmentAngle = 36;
    const targetAngle = 360 - (data.wheelIndex + 0.5) * segmentAngle;
    const currentMod = ((currentRotation % 360) + 360) % 360;
    const delta = ((targetAngle - currentMod) + 360) % 360;
    currentRotation += 360 * 6 + delta;
    $("wheel").style.transform = `rotate(${currentRotation}deg)`;

    await new Promise(resolve => setTimeout(resolve, 5000));
    showResult(data);
    $("tickets").textContent = data.tickets;
    $("status").textContent = data.tickets > 0 ? "Можешь попробовать ещё раз." : "Билеты закончились. Приглашай друзей!";
    await load();
  } catch (error) {
    $("status").textContent = error.message;
    await load();
  } finally {
    spinning = false;
    $("spin").disabled = Number($("tickets").textContent) < 1;
    if (Number($("tickets").textContent) > 0) $("spin").textContent = "КРУТИТЬ ЗА 1 БИЛЕТ";
  }
}

$("spin").addEventListener("click", spin);
load();

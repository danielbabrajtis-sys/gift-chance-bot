// Gift Chance circular roulette build 2026-12-10-7
const tg = window.Telegram?.WebApp;
tg?.ready();
tg?.expand();

const $ = id => document.getElementById(id);
const initData = tg?.initData || "";
let state = null;
let selected = [];
let confirmed = false;
let spinning = false;
let wheelRotation = 0;
let quickSpin = false;

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function api(path, method = "GET", body = null) {
  const headers = {"X-Telegram-Init-Data": initData, "Accept": "application/json"};
  const options = {method, headers, cache: "no-store"};
  if (body !== null && body !== undefined) {
    headers["Content-Type"] = "application/json; charset=utf-8";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Не удалось выполнить запрос.");
  return data;
}

function polar(radius, degrees) {
  const radians = degrees * Math.PI / 180;
  return {x: 160 + radius * Math.cos(radians), y: 160 + radius * Math.sin(radians)};
}

function sectorPath(index) {
  const center = -90 + index * 36;
  const start = polar(145, center - 18);
  const end = polar(145, center + 18);
  return `M 160 160 L ${start.x.toFixed(2)} ${start.y.toFixed(2)} A 145 145 0 0 1 ${end.x.toFixed(2)} ${end.y.toFixed(2)} Z`;
}

function renderWheel() {
  const rotor = $("wheelRotor");
  if (!rotor) return;
  const sectors = Array.from({length:10}, (_, index) => {
    const chosen = selected.includes(index);
    const label = polar(99, -90 + index * 36);
    const fill = chosen ? "#168653" : (index % 2 ? "#392650" : "#50336d");
    return `<g class="wheel-sector ${chosen ? "chosen" : ""}" data-cell="${index}">
      <path d="${sectorPath(index)}" fill="${fill}" stroke="#f0d18a" stroke-width="2.5"/>
      <text x="${label.x.toFixed(2)}" y="${(label.y+5).toFixed(2)}" text-anchor="middle">${String(index+1).padStart(2,"0")}</text>
      <circle cx="${polar(125,-90+index*36).x.toFixed(2)}" cy="${polar(125,-90+index*36).y.toFixed(2)}" r="3.5" fill="#ffe5a0"/>
    </g>`;
  }).join("");
  rotor.innerHTML = `<svg viewBox="0 0 320 320" role="group" aria-label="Рулетка из десяти секторов">
    <defs><clipPath id="botAvatarClip"><circle cx="160" cy="160" r="22"/></clipPath></defs>${sectors}
    <circle cx="160" cy="160" r="35" fill="#171027" stroke="#f4d58c" stroke-width="5"/>
    <circle cx="160" cy="160" r="25" fill="#d9a64e"/>
    <text x="160" y="166" text-anchor="middle" class="wheel-center-fallback">🎁</text>
    <image href="/roulette/bot-avatar" x="138" y="138" width="44" height="44" preserveAspectRatio="xMidYMid slice" clip-path="url(#botAvatarClip)"/>
  </svg>`;
  rotor.querySelectorAll(".wheel-sector").forEach(sector => {
    sector.addEventListener("click", () => {
      if (confirmed || spinning || !state?.rouletteEnabled) return;
      const index = Number(sector.dataset.cell);
      if (selected.includes(index)) selected = selected.filter(item => item !== index);
      else if (selected.length < 2) selected = [...selected, index];
      renderWheel();
      updateControls();
    });
  });
}

function updateControls() {
  $("selectionHelp").textContent = confirmed
    ? "Ставки зафиксированы. Запускай колесо!"
    : `Выбрано секторов: ${selected.length} из 2`;
  const rouletteEnabled = !!state?.rouletteEnabled;
  $("confirm").disabled = !rouletteEnabled || selected.length !== 2 || confirmed || spinning;
  $("spin").disabled = !rouletteEnabled || !confirmed || spinning || !state || state.tickets < 1;
  $("quickSpin").disabled = !rouletteEnabled;
  $("tickets").textContent = state ? state.tickets : "—";
  $("chance").textContent = state ? state.winChance + "%" : "—";
}

function renderHistory(items) {
  $("history").innerHTML = items.length ? items.map(item => {
    const date = new Date(item.date);
    const dateText = Number.isNaN(date.getTime()) ? item.date : date.toLocaleString("ru-RU");
    const cellText = Number.isInteger(item.cell) ? ` · сектор ${item.cell + 1}` : "";
    return `<div class="history-item"><div>
      <strong>${item.won ? "🎁 " + String(item.giftName) : "🌙 Без выигрыша"}</strong>
      <small>${dateText}${cellText}</small>
    </div><span class="${item.won ? "win" : "lose"}">${item.won ? "ПОБЕДА" : "МИМО"}</span></div>`;
  }).join("") : '<p class="empty">История пока пуста</p>';
}

async function load() {
  try {
    state = await api("/api/roulette/state");
    renderHistory(state.history || []);
    updateControls();
    $("status").textContent = !state.rouletteEnabled
      ? "Рулетка временно отключена администрацией."
      : state.tickets < 1
        ? "Билеты закончились. Приглашай друзей командой /invite."
        : "Выбери два сектора на колесе и крути!";
  } catch (error) {
    $("status").textContent = error.message;
    $("confirm").disabled = true;
    $("spin").disabled = true;
  }
}

async function animateToCell(target, fast = false) {
  const rotor = $("wheelRotor");
  const duration = fast ? 1500 : 5200;
  const easing = fast ? "cubic-bezier(.18,.72,.16,1)" : "cubic-bezier(.10,.72,.08,1)";
  const current = ((wheelRotation % 360) + 360) % 360;
  const needed = ((360 - target * 36 - current) % 360);
  wheelRotation += 360 * (fast ? 4 : 6) + needed;
  rotor.querySelectorAll(".wheel-sector text").forEach(label => {
    const x = Number(label.getAttribute("x"));
    const y = Number(label.getAttribute("y"));
    label.setAttribute("transform", `rotate(${-wheelRotation} ${x} ${y})`);
  });
  rotor.style.transition = `transform ${duration}ms ${easing}`;
  rotor.style.transform = `rotate(${wheelRotation}deg)`;
  await sleep(duration + 150);
  rotor.querySelectorAll(".wheel-sector").forEach((sector, index) => {
    sector.classList.toggle("landed", index === target);
  });

  // Return the wheel to its exact starting angle after showing the result.
  rotor.style.transition = "transform 700ms cubic-bezier(.22,.75,.2,1)";
  rotor.style.transform = "rotate(0deg)";
  await sleep(750);
  wheelRotation = 0;
  rotor.style.transition = "none";
  rotor.style.transform = "rotate(0deg)";
  renderWheel();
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
  if (spinning || !confirmed || !state || !state.rouletteEnabled || state.tickets < 1) return;
  spinning = true;
  $("spin").disabled = true;
  $("spin").textContent = "КОЛЕСО КРУТИТСЯ…";
  $("status").textContent = "Колесо набирает скорость…";
  $("result").classList.add("hidden");
  try {
    const selection = encodeURIComponent(selected.join(","));
    const data = await api(`/api/roulette/spin/${selection}`, "POST");
    await animateToCell(data.cell, quickSpin);
    await api("/api/roulette/announce", "POST", {attemptId: data.attemptId});
    state.tickets = data.tickets;
    state.giftsEnabled = data.giftsEnabled;
    state.winChance = 20;
    showResult(data);
    $("spin").classList.add("hidden");
    $("again").classList.remove("hidden");
    $("status").textContent = data.tickets > 0 ? "Можешь попробовать ещё раз." : "Билеты закончились. Приглашай друзей!";
    await load();
  } catch (error) {
    $("status").textContent = error.message;
    $("spin").textContent = "🎡 КРУТИТЬ ЗА 1 БИЛЕТ";
  } finally {
    spinning = false;
    updateControls();
  }
}

$("confirm").addEventListener("click", () => {
  if (selected.length !== 2 || spinning) return;
  confirmed = true;
  renderWheel();
  $("confirm").classList.add("hidden");
  $("spin").classList.remove("hidden");
  updateControls();
});
$("spin").addEventListener("click", spin);
$("quickSpin").addEventListener("click", () => {
  quickSpin = !quickSpin;
  $("quickSpin").textContent = quickSpin ? "⚡ Быстрое вращение: ВКЛ" : "⚡ Быстрое вращение: ВЫКЛ";
  $("quickSpin").classList.toggle("quick-on", quickSpin);
});
$("again").addEventListener("click", () => {
  selected = [];
  confirmed = false;
  $("again").classList.add("hidden");
  $("spin").classList.add("hidden");
  $("confirm").classList.remove("hidden");
  $("spin").textContent = "🎡 КРУТИТЬ ЗА 1 БИЛЕТ";
  $("result").classList.add("hidden");
  renderWheel();
  updateControls();
});
renderWheel();
load();

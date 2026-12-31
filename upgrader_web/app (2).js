const tg = window.Telegram?.WebApp;
tg?.ready();
tg?.expand();

const $ = (id) => document.getElementById(id);
const initData = tg?.initData || "";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

let state = null;
let busy = false;
let source = null;
let target = null;
let wheelStakeMode = "stars";
let selectedMult = 1.2;
let fingerRotation = 0;

async function api(path, method = "GET", body) {
  const r = await fetch(path, {
    method,
    headers: {
      "X-Telegram-Init-Data": initData,
      "Content-Type": "application/json",
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  const d = await r.json();
  if (!r.ok) throw Error(d.error || "Ошибка запроса");
  return d;
}

function openPage(pageId) {
  document.querySelectorAll(".page").forEach((el) => el.classList.toggle("active", el.id === pageId));
  document.querySelectorAll(".nav-btn").forEach((btn) => btn.classList.toggle("active", btn.dataset.page === pageId));
}

document.querySelectorAll(".nav-btn").forEach((btn) => {
  btn.onclick = () => openPage(btn.dataset.page);
});

function createItemCard(item, btnLabel, onAction) {
  const card = document.createElement("div");
  card.className = "gift-card";
  const qtyText = item.quantity ? ` · ×${item.quantity}` : "";
  card.innerHTML = `<div class="emoji">${item.emoji}</div><b>${item.name}${qtyText}</b><small>★ ${item.value}</small>`;
  if (onAction) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = btnLabel;
    btn.onclick = onAction;
    card.appendChild(btn);
  }
  return card;
}

function updateChanceUI() {
  if (wheelStakeMode === "stars") {
    const chancePct = Math.max(2, Math.min(90, Math.round((100 / selectedMult) * 0.95)));
    $("chance").textContent = chancePct + "%";
    $("sectorArc").style.background = `conic-gradient(rgba(49, 185, 118, 0.36) 0 ${chancePct}%, rgba(215, 45, 75, 0.08) ${chancePct}% 100%)`;
    $("doUpgrade").disabled = false;
  } else {
    if (source && target && target.value > source.value) {
      const approx = Math.max(1, Math.min(85, Math.round((source.value / target.value) * 85)));
      $("chance").textContent = approx + "%";
      $("sectorArc").style.background = `conic-gradient(rgba(49, 185, 118, 0.36) 0 ${approx}%, rgba(215, 45, 75, 0.08) ${approx}% 100%)`;
      $("doUpgrade").disabled = false;
    } else {
      $("chance").textContent = "—";
      $("sectorArc").style.background = "conic-gradient(rgba(215, 45, 75, 0.08) 0 100%)";
      $("doUpgrade").disabled = true;
    }
  }
}

function setMode(mode) {
  wheelStakeMode = mode;
  $("stakeStars").classList.toggle("active", mode === "stars");
  $("stakeGift").classList.toggle("active", mode === "gift");
  $("stakeAmount").style.display = mode === "stars" ? "block" : "none";

  if (mode === "stars") {
    const stake = Number($("stakeAmount").value) || 10;
    $("sourceBody").innerHTML = `<div class="cards-icon">★</div><span class="gold-link">${stake} ★</span>`;
    $("targetBody").innerHTML = `<div class="plus-sign">×${selectedMult}</div><strong class="white-link">${Math.round(stake * selectedMult)} ★</strong><span class="sub-link">Множитель</span>`;
  } else {
    $("sourceBody").innerHTML = source
      ? `<div class="cards-icon">${source.emoji}</div><span class="gold-link">${source.name} (${source.value} ★)</span>`
      : `<div class="cards-icon">🃏</div><span class="gold-link">Выбрать ставку</span>`;
    $("targetBody").innerHTML = target
      ? `<div class="cards-icon">${target.emoji}</div><strong class="white-link">${target.name}</strong><span class="sub-link">${target.value} ★</span>`
      : `<div class="plus-sign">＋</div><strong class="white-link">Выбрать подарок</strong><span class="sub-link">Каталог подарков</span>`;
  }
  updateChanceUI();
}

$("stakeStars").onclick = () => setMode("stars");
$("stakeGift").onclick = () => setMode("gift");
$("stakePlus").onclick = () => setMode(wheelStakeMode === "stars" ? "gift" : "stars");

$("stakeAmount").oninput = () => {
  if (wheelStakeMode === "stars") setMode("stars");
};

document.querySelectorAll(".mult-btn").forEach((btn) => {
  btn.onclick = () => {
    document.querySelectorAll(".mult-btn").forEach((b) => {
      b.classList.remove("active");
      b.querySelector("small").textContent = "Нажать";
    });
    btn.classList.add("active");
    btn.querySelector("small").textContent = "Выбрано";
    selectedMult = parseFloat(btn.dataset.mult);
    if (wheelStakeMode === "stars") setMode("stars");
  };
});

$("applyMultBtn").onclick = () => {
  const val = parseFloat($("customMult").value);
  if (!val || val < 1.05 || val > 50) {
    $("upgradeResult").textContent = "Укажи множитель от 1.05 до 50";
    return;
  }
  document.querySelectorAll(".mult-btn").forEach((b) => {
    b.classList.remove("active");
    b.querySelector("small").textContent = "Нажать";
  });
  selectedMult = val;
  $("upgradeResult").textContent = "";
  if (wheelStakeMode === "stars") setMode("stars");
};

function openCatalog(type) {
  if (!state) return;
  const drawer = $("catalogDrawer");
  const list = $("drawerList");
  list.innerHTML = "";
  drawer.classList.remove("hidden");

  if (type === "source") {
    $("drawerTitle").textContent = "Выбери предмет из инвентаря";
    const inv = state.inventory || [];
    if (!inv.length) {
      list.innerHTML = '<div class="empty">Инвентарь пуст. Купи подарок в Маркете!</div>';
      return;
    }
    inv.forEach((item) => {
      list.appendChild(
        createItemCard(item, "Поставить", () => {
          source = item;
          setMode("gift");
          drawer.classList.add("hidden");
        })
      );
    });
  } else {
    $("drawerTitle").textContent = "Каталог желаемых подарков";
    const gifts = state.gifts || [];
    gifts.forEach((item) => {
      list.appendChild(
        createItemCard(item, "Выбрать цель", () => {
          target = item;
          setMode("gift");
          drawer.classList.add("hidden");
        })
      );
    });
  }
}

$("sourceSlot").onclick = () => {
  if (wheelStakeMode === "stars") setMode("gift");
  openCatalog("source");
};

$("targetSlot").onclick = () => {
  if (wheelStakeMode === "stars") setMode("gift");
  openCatalog("target");
};

$("closeDrawer").onclick = () => $("catalogDrawer").classList.add("hidden");

function renderPages() {
  if (!state) return;
  $("tickets").textContent = state.tickets ?? 0;
  $("feed").textContent = `🔥 ${state.user?.name || "Игрок"} вошёл в Gift Chance • Upgrader Arena`;

  const inv = state.inventory || [];
  $("inventoryList").innerHTML = "";
  if (!inv.length) {
    $("inventoryList").innerHTML = '<div class="empty">В инвентаре пока нет подарков</div>';
  } else {
    inv.forEach((item) => {
      $("inventoryList").appendChild(
        createItemCard(item, "В апгрейд", () => {
          source = item;
          setMode("gift");
          openPage("upgrade");
        })
      );
    });
  }

  $("marketList").innerHTML = "";
  (state.market || []).forEach((item) => {
    const card = createItemCard(item, `Купить · ${item.value} ★`, async () => {
      if (busy) return;
      busy = true;
      try {
        await api("/api/market/buy", "POST", { key: item.key, quantity: 1 });
        $("upgradeResult").textContent = `✅ Куплен подарок: ${item.name}`;
        await loadState();
      } catch (e) {
        $("upgradeResult").textContent = e.message;
      } finally {
        busy = false;
      }
    });
    $("marketList").appendChild(card);
  });

  $("profName").textContent = state.user?.name || "Игрок";
  $("profTickets").textContent = `${state.tickets ?? 0} ★`;
  $("profItems").textContent = inv.reduce((sum, x) => sum + x.quantity, 0);
  $("profUpgrades").textContent = (state.history || []).length;
  $("profRefs").textContent = state.referrals ?? 0;

  $("historyList").innerHTML = "";
  const hist = state.history || [];
  if (!hist.length) {
    $("historyList").innerHTML = '<div class="empty">История апгрейдов пуста</div>';
  } else {
    hist.forEach((h) => {
      const row = document.createElement("div");
      row.className = "hist-item";
      row.innerHTML = `<span>${h.source} → ${h.target}</span><strong style="color:${h.won ? "#4ade80" : "#f87171"}">${h.won ? "Успех" : "Сгорел"}</strong>`;
      $("historyList").appendChild(row);
    });
  }
}

async function loadState() {
  try {
    state = await api("/api/state");
    renderPages();
  } catch (e) {
    $("upgradeResult").textContent = e.message;
  }
}

$("doUpgrade").onclick = async () => {
  if (busy) return;
  busy = true;
  $("doUpgrade").disabled = true;
  $("upgradeResult").textContent = "Проклятая техника активирована…";

  try {
    if (wheelStakeMode === "stars") {
      const stake = Number($("stakeAmount").value);
      if (!Number.isInteger(stake) || stake < 1) throw Error("Укажи ставку от 1 ★");
      const res = await api("/api/wheel", "POST", { stake });
      const targetDeg = res.won ? 90 : 270;
      const currentMod = ((fingerRotation % 360) + 360) % 360;
      fingerRotation += 1440 + ((targetDeg - currentMod + 360) % 360);
      $("fingerSpinner").style.transform = `rotate(${fingerRotation}deg)`;
      await sleep(3300);
      $("upgradeResult").textContent = res.won
        ? `⚔️ ПОБЕДА! Выигрыш +${res.payout} ★`
        : `🩸 РАССЕЧЕНИЕ! Потеряно −${res.stake} ★`;
      $("tickets").textContent = res.tickets;
    } else {
      if (!source || !target) throw Error("Выбери свою ставку и желаемый подарок");
      const res = await api("/api/upgrade", "POST", { source: source.key, target: target.key });
      const chance = Math.max(0.01, Math.min(0.99, res.chance || 0.25));
      const pct = Math.round(chance * 100);
      $("chance").textContent = pct + "%";
      $("sectorArc").style.background = `conic-gradient(rgba(49, 185, 118, 0.36) 0 ${pct}%, rgba(215, 45, 75, 0.08) ${pct}% 100%)`;

      const targetDeg = res.won ? chance * 180 : chance * 360 + (1 - chance) * 180;
      const currentMod = ((fingerRotation % 360) + 360) % 360;
      fingerRotation += 1440 + ((targetDeg - currentMod + 360) % 360);
      $("fingerSpinner").style.transform = `rotate(${fingerRotation}deg)`;
      await sleep(3300);

      $("upgradeResult").textContent = res.won
        ? `⚔️ УСПЕХ! Получен подарок: ${target.name}`
        : `🩸 РАССЕЧЕНИЕ! Предмет сгорел`;
      source = null;
      target = null;
      setMode("gift");
    }
  } catch (e) {
    $("upgradeResult").textContent = e.message;
  } finally {
    busy = false;
    $("doUpgrade").disabled = false;
    await loadState();
  }
};

setMode("stars");
loadState();
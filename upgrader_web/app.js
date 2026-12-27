const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
let page = "upgrade";
let profileTab = "overview";
let state = null;
let selectedSource = "";
let selectedTarget = "";
let mode = "gift";
let busy = false;

const fmt = n => Number(n || 0).toLocaleString("ru-RU");
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const gifts = () => state && Array.isArray(state.gifts) ? state.gifts : [];
const inventory = () => state && Array.isArray(state.inventory) ? state.inventory : [];
const giftByKey = key => gifts().find(g => g.key === key);
const giftName = key => { const g = giftByKey(key); return g ? g.name : key; };
const giftEmoji = key => { const g = giftByKey(key); return g ? g.emoji : "🎁"; };
const giftValue = key => { const g = giftByKey(key); return g ? Number(g.value || 0) : 0; };
const balance = () => Number(state && state.starBalance || 0);

function toast(message) {
  const node = document.createElement("div");
  node.className = "toast";
  node.textContent = message;
  document.body.append(node);
  setTimeout(() => node.remove(), 2600);
}
function apiHeaders() {
  const initData = tg && tg.initData ? tg.initData : "";
  return {"Content-Type":"application/json","X-Telegram-Init-Data":initData};
}
async function loadState() {
  try {
    const response = await fetch("/api/upgrader/state", {headers:apiHeaders(),cache:"no-store"});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Не удалось загрузить профиль.");
    state = data;
    if (!selectedSource || !inventory().some(x => x.key === selectedSource && x.quantity > 0)) {
      selectedSource = inventory().length ? inventory()[0].key : "";
    }
    if (!selectedTarget || !giftByKey(selectedTarget)) {
      selectedTarget = gifts().find(x => x.key !== selectedSource && Number(x.value) > giftValue(selectedSource))?.key || "";
    }
    render();
  } catch (error) {
    state = null;
    render();
    if (error.message) toast(error.message);
  }
}
function nav(next) {
  page = next;
  render();
  $$(".tab").forEach(button => button.classList.toggle("active", button.dataset.nav === next));
}
function head(title, subtitle) {
  return '<div class="page-head"><div><h1>'+title+'</h1><p>'+subtitle+'</p></div><span class="online-dot">● ONLINE</span></div>';
}
function giftTile(gift, selected, action, owned) {
  return '<button class="gift-tile '+(selected ? "selected" : "")+'" data-'+action+'="'+esc(gift.key)+'"><span class="gift-art">'+esc(gift.emoji || "🎁")+'</span><b>'+esc(gift.name)+'</b><small>★ '+fmt(gift.value)+'</small>'+(owned ? '<em>×'+fmt(owned)+'</em>' : '')+'</button>';
}
function chanceForSelection() {
  if (!selectedTarget) return 0;
  const targetValue = giftValue(selectedTarget);
  const sourceValue = mode === "stars" ? Number($("#stakeStars")?.value || 100) : giftValue(selectedSource);
  if (!sourceValue || targetValue <= sourceValue) return 0;
  return Math.max(0.5, Math.min(95, 96 * sourceValue / targetValue));
}
function upgradePage() {
  if (!state) return '<section class="empty-state"><div class="empty-icon">↗</div><h2>Открой приложение в Telegram</h2><p>Профиль, баланс и предметы загружаются через Telegram.</p></section>';
  const owned = inventory();
  const chance = chanceForSelection();
  const source = mode === "gift" ? giftByKey(selectedSource) : null;
  const target = giftByKey(selectedTarget);
  const sourceContent = mode === "gift"
    ? (source
      ? '<div class="selected-art">'+esc(source.emoji)+'</div><b>'+esc(source.name)+'</b><span>★ '+fmt(source.value)+'</span>'
      : '<div class="selected-art muted">＋</div><b>Нет подарков</b><span>Попробуй пополнить инвентарь</span>')
    : '<div class="selected-art">★</div><input id="stakeStars" class="stake-input" type="number" min="1" max="1000000" placeholder="Сумма" value="100"><span>Баланс: ★ '+fmt(balance())+'</span>';
  const targetContent = target
    ? '<div class="selected-art">'+esc(target.emoji)+'</div><b>'+esc(target.name)+'</b><span>★ '+fmt(target.value)+'</span>'
    : '<div class="selected-art muted">?</div><b>Выбери цель</b><span>Из списка ниже</span>';
  const targetValue = mode === "stars" ? Number($("#stakeStars")?.value || 100) : giftValue(selectedSource);
  const targetGifts = gifts().filter(g => Number(g.value) > targetValue);
  return head("АПГРЕЙД","Обменивай подарки на более ценные") +
    '<section class="upgrade-card">'+
      '<div class="mode-switch"><button data-mode="gift" class="'+(mode === "gift" ? "active" : "")+'">Подарок</button><button data-mode="stars" class="'+(mode === "stars" ? "active" : "")+'">Звёзды</button></div>'+
      '<div class="selection-row">'+
        '<div class="selection-box"><small>'+(mode === "gift" ? "ТВОЙ ПОДАРОК" : "ТВОЯ СТАВКА")+'</small>'+sourceContent+'</div>'+
        '<div class="swap-icon">↗</div>'+
        '<div class="selection-box target-box"><small>ЖЕЛАЕМЫЙ ПОДАРОК</small>'+targetContent+'</div>'+
      '</div>'+
      (busy ? '<div class="spin-stage"><div class="spin-pointer">▼</div><div class="spin-track"><div class="spin-strip">🎁　✨　🎀　💎　🎁　🌟　🎁　✨　🎀　💎</div></div><small>ОПРЕДЕЛЯЕМ РЕЗУЛЬТАТ...</small></div>' : '')+      '<div class="chance-wrap"><div><small>ШАНС УСПЕХА</small><strong>'+chance.toFixed(2).replace(".",",")+'%</strong></div><div class="chance-track"><i style="width:'+chance+'%"></i></div></div>'+
      '<button class="primary-button" data-action="upgrade" '+(busy || !selectedTarget || (mode === "gift" && !selectedSource) || chance <= 0 ? "disabled" : "")+'>'+(busy ? "КРУТИМ..." : "УЛУЧШИТЬ")+'</button>'+
      '<p class="fineprint">Шанс рассчитывается сервером перед попыткой. Результат и списание предмета подтверждает сервер.</p>'+
    '</section>'+
    (mode === "gift" ? '<section class="picker-section"><div class="section-title"><h2>МОИ ПОДАРКИ</h2><span>'+owned.length+' предметов</span></div>'+(owned.length ? '<div class="gift-grid">'+owned.map(item => {const g = giftByKey(item.key) || {key:item.key,name:item.name,emoji:item.emoji,value:item.value}; return giftTile(g,item.key===selectedSource,"source",item.quantity);}).join("")+'</div>' : '<div class="inline-empty">Инвентарь пока пуст. Здесь появятся твои подарки.</div>')+'</section>' : '')+
    '<section class="picker-section"><div class="section-title"><h2>ВЫБЕРИ ЦЕЛЬ</h2><span>'+targetGifts.length+' подарков</span></div><div class="gift-grid">'+targetGifts.map(g => giftTile(g,g.key===selectedTarget,"target",0)).join("")+'</div></section>';
}
function profilePage() {
  if (!state) return '<section class="empty-state"><div class="empty-icon">◉</div><h2>Профиль недоступен</h2><p>Открой мини-приложение через Telegram, чтобы загрузить свои данные.</p></section>';
  const stats = state.stats || {};
  const history = Array.isArray(state.history) ? state.history : [];
  const inv = inventory();
  const wins = Number(stats.wins || 0);
  const rounds = Number(stats.rounds || 0);
  const winRate = rounds ? (wins / rounds * 100).toFixed(1).replace(".",",") : "0";
  let body = "";
  if (profileTab === "overview") {
    body = '<div class="profile-stats"><div class="stat-card"><small>ВСЕГО ОБОРОТОВ</small><b>'+fmt(rounds)+'</b></div><div class="stat-card"><small>ПОБЕД</small><b>'+fmt(wins)+'</b></div><div class="stat-card"><small>ОБОРОТ</small><b>★ '+fmt(stats.turnover || 0)+'</b></div><div class="stat-card"><small>ВИНРЕЙТ</small><b>'+winRate+'%</b></div></div>'+
      '<section class="profile-panel"><div class="section-title"><h2>ПОСЛЕДНИЕ ДЕЙСТВИЯ</h2><button class="text-button" data-profile-tab="history">Вся история →</button></div>'+historyList(history.slice(0,4))+'</section>'+
      '<section class="profile-panel"><div class="section-title"><h2>ИНВЕНТАРЬ</h2><button class="text-button" data-profile-tab="inventory">Все предметы →</button></div>'+inventoryPreview(inv.slice(0,4))+'</section>';
  } else if (profileTab === "history") {
    body = '<section class="profile-panel"><div class="section-title"><h2>ИСТОРИЯ АПГРЕЙДОВ</h2><span>Последние операции · '+fmt(rounds)+' всего</span></div>'+historyList(history)+'</section>';
  } else {
    body = '<section class="profile-panel"><div class="section-title"><h2>МОЙ ИНВЕНТАРЬ</h2><span>'+inv.reduce((n,x)=>n+Number(x.quantity||0),0)+' шт.</span></div>'+inventoryPreview(inv)+'</section>'+
      '<button class="secondary-button" data-action="claim" '+(inv.length ? "" : "disabled")+'>ЗАПРОСИТЬ ВЫВОД ПОДАРКОВ</button>';
  }
  return head("ПРОФИЛЬ","Твоя статистика и активность")+
    '<section class="user-card"><div class="user-avatar">◉</div><div class="user-meta"><b>'+esc(state.user?.name || "Игрок")+'</b><small>ID '+esc(state.user?.id || "")+'</small></div><div class="user-balance"><small>БАЛАНС</small><b>★ '+fmt(balance())+'</b></div></section>'+
    '<div class="profile-tabs"><button data-profile-tab="overview" class="'+(profileTab==="overview"?"active":"")+'">Обзор</button><button data-profile-tab="history" class="'+(profileTab==="history"?"active":"")+'">История</button><button data-profile-tab="inventory" class="'+(profileTab==="inventory"?"active":"")+'">Инвентарь</button></div>'+body;
}
function historyList(items) {
  if (!items.length) return '<div class="inline-empty">Пока нет совершённых апгрейдов.</div>';
  return '<div class="history-list">'+items.map(item => { const from = item.type === "stars" ? item.source : giftName(item.source); const to = giftName(item.target); return '<div class="history-row"><div class="history-icon '+(item.won?"win":"lose")+'">'+(item.won?"✓":"×")+'</div><div class="history-main"><b>'+esc(from)+' <span>→</span> '+esc(to)+'</b><small>'+esc(item.date || "Дата не указана")+' · '+(item.type==="stars"?"Ставка звёздами":"Подарок")+'</small></div><strong class="'+(item.won?"positive":"negative")+'">'+(item.won?"Успех":"Неудача")+'</strong></div>'; }).join("")+'</div>';
}
function inventoryPreview(items) {
  if (!items.length) return '<div class="inline-empty">Инвентарь пока пуст.</div>';
  return '<div class="inventory-list">'+items.map(item => '<div class="inventory-row"><span class="inventory-emoji">'+esc(item.emoji || "🎁")+'</span><div><b>'+esc(item.name || giftName(item.key))+'</b><small>★ '+fmt(item.value || giftValue(item.key))+'</small></div><strong>×'+fmt(item.quantity)+'</strong></div>').join("")+'</div>';
}
function render() {
  $("#view").innerHTML = page === "upgrade" ? upgradePage() : profilePage();
  $$(".tab").forEach(button => button.classList.toggle("active", button.dataset.nav === page));
}
function modal(title, message) {
  $("#modalRoot").innerHTML = '<div class="modal-backdrop" data-action="close"><div class="modal"><h2>'+esc(title)+'</h2><p>'+esc(message)+'</p><button class="primary-button" data-action="close">ПОНЯТНО</button></div></div>';
}
async function runUpgrade() {
  if (busy) return;
  const payload = mode === "stars" ? {source:"",target:selectedTarget,stakeStars:Number($("#stakeStars")?.value || 0)} : {source:selectedSource,target:selectedTarget,stakeStars:0};
  if (!payload.target || (mode === "gift" && !payload.source)) return toast("Сначала выбери предметы.");
  if (mode === "stars" && (!payload.stakeStars || payload.stakeStars < 1 || payload.stakeStars > 1000000)) return toast("Укажи ставку от 1 до 1 000 000 звёзд.");
  busy = true;
  render();
  try {
    const response = await fetch("/api/upgrader/upgrade",{method:"POST",headers:apiHeaders(),body:JSON.stringify(payload)});
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Не удалось выполнить апгрейд.");
    await new Promise(resolve => setTimeout(resolve, 1100));
    await loadState();
    modal(result.won ? "АПГРЕЙД УДАЛСЯ!" : "НЕ ПОВЕЗЛО", result.result || (result.won ? "Подарок получен." : "Попробуй ещё раз."));
  } catch(error) {
    toast(error.message || "Ошибка апгрейда.");
  } finally {
    busy = false;
    render();
  }
}
async function claimInventory() {
  try {
    const response = await fetch("/api/upgrader/claim",{method:"POST",headers:apiHeaders(),body:"{}"});
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Не удалось отправить заявку.");
    await loadState();
    modal("ЗАЯВКА ОТПРАВЛЕНА",result.message || "Заявка на вывод отправлена.");
  } catch(error) { toast(error.message); }
}

document.addEventListener("click", event => {
  const navButton = event.target.closest("[data-nav]");
  if (navButton) { nav(navButton.dataset.nav); return; }
  const profileButton = event.target.closest("[data-profile-tab]");
  if (profileButton) { profileTab = profileButton.dataset.profileTab; render(); return; }
  const modeButton = event.target.closest("[data-mode]");
  if (modeButton) {
    mode = modeButton.dataset.mode;
    const minValue = mode === "stars" ? 100 : giftValue(selectedSource);
    if (giftValue(selectedTarget) <= minValue) selectedTarget = gifts().find(g => Number(g.value) > minValue)?.key || "";
    render(); return;
  }
  const sourceButton = event.target.closest("[data-source]");
  if (sourceButton) {
    selectedSource = sourceButton.dataset.source;
    if (giftValue(selectedTarget) <= giftValue(selectedSource)) selectedTarget = gifts().find(g => Number(g.value)>giftValue(selectedSource))?.key || "";
    render(); return;
  }
  const targetButton = event.target.closest("[data-target]");
  if (targetButton) { selectedTarget = targetButton.dataset.target; render(); return; }
  const action = event.target.closest("[data-action]");
  if (action) {
    if (action.dataset.action === "upgrade") runUpgrade();
    if (action.dataset.action === "claim") claimInventory();
    if (action.dataset.action === "close") $("#modalRoot").innerHTML = "";
  }
});
document.addEventListener("input", event => {
  if (event.target.id === "stakeStars") {
    const value = Number(event.target.value || 0);
    const targetGrid = $("#view .picker-section:last-child .gift-grid");
    if (targetGrid) targetGrid.innerHTML = gifts().filter(g => Number(g.value)>value).map(g => giftTile(g,g.key===selectedTarget,"target",0)).join("");
    const chance = chanceForSelection();
    const strong = $("#view .chance-wrap strong");
    const bar = $("#view .chance-track i");
    if (strong) strong.textContent = chance.toFixed(2).replace(".",",")+"%";
    if (bar) bar.style.width = chance+"%";
    const button = $("#view [data-action=upgrade]");
    if (button) button.disabled = !selectedTarget || chance <= 0 || busy;
  }
});
$("#profileButton").addEventListener("click", () => nav("profile"));
$("#balanceButton").addEventListener("click", () => nav("profile"));
if (tg) { tg.ready(); tg.expand(); }
render();
loadState();
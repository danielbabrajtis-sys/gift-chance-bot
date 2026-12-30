const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
if (tg) { tg.ready(); tg.expand(); }
let page="games", profileTab="overview", state=null, marketCatalog=[], marketModels=[], marketDetails={}, marketDetailPromises={}, selectedSource="", selectedTarget="", mode="gift", stakeStarsAmount=100, busy=false, picker=null, pickerQuery="", marketDetail=null, detailLoading=false, spinResult=null;
const fmt=n=>Number(n||0).toLocaleString("ru-RU");
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const safeUrl=s=>{try{const u=new URL(String(s||""),location.href);return ["https:","http:"].includes(u.protocol)?u.href:""}catch(_){return ""}};
const gifts=()=>state&&Array.isArray(state.gifts)?state.gifts:[];
const inventory=()=>state&&Array.isArray(state.inventory)?state.inventory:[];
const balance=()=>Number(state&&state.starBalance||0);
const allMarketItems=()=>marketCatalog.concat(marketModels);
const giftByKey=key=>gifts().find(g=>g.key===key)||allMarketItems().find(g=>g.key===key);
const giftName=key=>{const g=giftByKey(key);return g?g.name:key};
const giftValue=key=>{const g=giftByKey(key);return Number(g?(g.valueStars||g.value||0):0)};
const giftImage=key=>{const g=giftByKey(key);return safeUrl(g&&(g.image||g.imageUrl))};
const pct=(n)=>Number(n||0).toFixed(2).replace(".",",");
function toast(message){const n=document.createElement("div");n.className="toast";n.textContent=message;document.body.append(n);setTimeout(()=>n.remove(),2800)}
function apiHeaders(){const initData=tg&&typeof tg.initData==="string"?tg.initData:"";if(!initData)console.error("Telegram WebApp initData is empty; launch context is missing.");return {"Content-Type":"application/json","X-Telegram-Init-Data":initData}}
async function loadCatalog(){
 try{
  const r=await fetch("/api/upgrader/catalog",{cache:"no-store"});
  const d=await r.json();if(!r.ok)throw new Error(d.error||"Каталог временно недоступен.");
  marketCatalog=(d.gifts||[]).filter(g=>g.key&&Number(g.valueStars)>0).sort((a,b)=>Number(a.valueStars)-Number(b.valueStars));
  return true;
 }catch(e){toast(e.message||"Не удалось загрузить рыночный каталог.");return false}
}
async function fetchMarketDetail(slug){
 if(marketDetails[slug])return marketDetails[slug];
 if(marketDetailPromises[slug])return marketDetailPromises[slug];
 marketDetailPromises[slug]=(async()=>{
  const r=await fetch("/api/upgrader/catalog/"+encodeURIComponent(slug),{cache:"no-store"}),d=await r.json();
  if(!r.ok)throw new Error(d.error||"Не удалось загрузить коллекцию.");
  marketDetails[slug]=d;
  const models=(d.models||[]).filter(m=>m.key&&Number(m.valueStars)>0).map(m=>({key:m.key,name:(d.gift?.name||d.name||slug)+" · "+m.name,image:m.image,valueStars:m.valueStars,market:m.market||m.floor?.market,slug:m.slug}));
  marketModels=marketModels.filter(m=>!String(m.key).startsWith("market_"+slug+"_")).concat(models);
  return d;
 })();
 try{return await marketDetailPromises[slug]}finally{delete marketDetailPromises[slug]}
}
function hydrateCollectionCovers(){
 const root=$(".picker-sheet .sheet-scroll");
 if(!root||!("IntersectionObserver" in window))return;
 const observer=new IntersectionObserver(entries=>{
  entries.forEach(entry=>{
   if(!entry.isIntersecting)return;
   const card=entry.target,slug=card.dataset.collection;
   observer.unobserve(card);
   fetchMarketDetail(slug).then(d=>{
    const url=safeUrl(d.image||(d.models||[]).find(m=>m.image)?.image);
    if(!url)return;
    const fallback=card.querySelector(".art-fallback");
    const img=document.createElement("img");img.className="gift-art-img";img.alt="";img.loading="lazy";img.onerror=()=>{img.remove();if(fallback)fallback.style.display="grid"};img.src=url;
    if(fallback){card.insertBefore(img,fallback);fallback.style.display="none"}else card.prepend(img);
   }).catch(()=>{});
  });
 },{root,rootMargin:"180px"});
 root.querySelectorAll(".catalog-item[data-collection]").forEach(card=>observer.observe(card));
}
async function loadState(){
 try{
  const r=await fetch("/api/upgrader/state",{headers:apiHeaders(),cache:"no-store"});let d=await r.json();
  if(!r.ok)throw new Error(d.error||"Не удалось загрузить профиль.");
  const relevantKeys=(d.inventory||[]).map(x=>x.key).concat((d.history||[]).flatMap(x=>[x.source,x.target]).filter(x=>typeof x==="string"&&x.startsWith("market_")));
  const ownedSlugs=[...new Set(relevantKeys.map(key=>{const hit=marketCatalog.filter(g=>String(key).startsWith("market_"+g.slug+"_")).sort((a,b)=>b.slug.length-a.slug.length)[0];return hit?hit.slug:null}).filter(Boolean))];
  for(const slug of ownedSlugs){try{await fetchMarketDetail(slug)}catch(_){}}
  if(ownedSlugs.length){const rr=await fetch("/api/upgrader/state",{headers:apiHeaders(),cache:"no-store"});if(rr.ok)d=await rr.json()}
  state=d;
  if(!selectedSource||!inventory().some(x=>x.key===selectedSource&&x.quantity>0))selectedSource=inventory().length?inventory()[0].key:"";
  if(!selectedTarget||!giftByKey(selectedTarget))selectedTarget="";
  render();
 }catch(e){state=null;render();if(e.message)toast(e.message)}
}
function nav(next){page=next;render();$(".tab").forEach(b=>b.classList.toggle("active",b.dataset.nav===next))}
function head(title,subtitle){return '<div class="page-head"><div><h1>'+title+'</h1><p>'+subtitle+'</p></div><span class="market-live"><i></i> MARKET LIVE</span></div>'}
function art(item,cls){const url=safeUrl(item&&(item.image||item.imageUrl));return url?'<img class="'+(cls||"gift-art-img")+'" src="'+esc(url)+'" alt="" loading="lazy" onerror="this.style.display=\'none\';this.nextElementSibling.style.display=\'grid\'"><span class="art-fallback" style="display:none">🎁</span>':'<span class="art-fallback">🎁</span>'}
function selectedCard(label,item,empty,action){
 return '<button class="pick-card '+(item?"has-item":"")+'" data-open-picker="'+action+'"><small>'+label+'</small><div class="pick-card-art">'+(item?art(item):'<span class="plus">＋</span>')+'</div><b>'+(item?esc(item.name):empty)+'</b><span>'+(item?'★ '+fmt(item.valueStars||item.value):'Нажми, чтобы выбрать')+'</span><i class="pick-edit">＋</i></button>'
}
function chanceForSelection(){
 if(!selectedTarget)return 0;
 const source=mode==="stars"?Number($("#stakeStars")?.value||0):giftValue(selectedSource);
 const target=giftValue(selectedTarget);
 if(!source||target<=source)return 0;
 return Math.max(.5,Math.min(95,96*source/target));
}
function multiplierButtons(){
 const source=mode==="stars"?Number($("#stakeStars")?.value||0):giftValue(selectedSource);
 return '<div class="multiplier-row">'+[1.5,2,4,8].map(x=>'<button data-multiplier="'+x+'" '+(!source?'disabled':'')+'>×'+x+'</button>').join("")+'</div>';
}
function upgradePage(){
 if(!state)return '<section class="empty-state"><div class="empty-icon">✦</div><h2>Открой приложение в Telegram</h2><p>Профиль, баланс и предметы доступны после запуска мини-приложения через бота.</p></section>';
 const source=mode==="gift"?inventory().find(x=>x.key===selectedSource):null;
 const target=giftByKey(selectedTarget);
 const chance=chanceForSelection();
 return head("АПГРЕЙД","Улучши подарок и попробуй получить более редкий")+
 '<section class="upgrade-shell">'+
  '<div class="mode-switch"><button data-mode="gift" class="'+(mode==="gift"?"active":"")+'">🎁 Подарок</button><button data-mode="stars" class="'+(mode==="stars"?"active":"")+'">★ Звёзды</button></div>'+
  '<div class="pick-grid">'+
   (mode==="gift"?selectedCard("ТВОЯ СТАВКА",source?Object.assign({},source,{value:source.value||giftValue(source.key),image:giftImage(source.key)}):null,"Выбрать подарок","source"):
    '<div class="pick-card stars-card"><small>ТВОЯ СТАВКА</small><div class="stars-input-wrap"><span>★</span><input id="stakeStars" type="number" min="1" max="1000000" value="'+fmt(stakeStarsAmount)+'" inputmode="numeric"></div><b>Игровые звёзды</b><span>Баланс: ★ '+fmt(balance())+'</span></div>')+
   '<div class="pick-arrow"><span>➜</span></div>'+
   selectedCard("ЖЕЛАЕМЫЙ ПОДАРОК",target?Object.assign({},target,{value:target.valueStars||target.value}):null,"Выбрать цель","target")+
  '</div>'+
  '<div class="multiplier-heading"><span>БЫСТРЫЙ ВЫБОР ЦЕЛИ</span><small>от цены ставки</small></div>'+multiplierButtons()+
  (busy?'<div class="roulette-stage" id="rouletteStage"><div class="roulette-labels"><span class="lose-label">ПРОИГРЫШ</span><span class="win-label">ПОБЕДА</span></div><div class="roulette-disc" id="rouletteDisc" style="--chance:'+Number(spinResult&&spinResult.chance||chance)+'"><div class="roulette-needle" id="rouletteNeedle"><i></i></div><div class="roulette-hub">★</div></div><div class="roulette-caption">СТРЕЛКА ОСТАНОВИТСЯ НА РЕЗУЛЬТАТЕ</div></div>':
  '<div class="chance-panel"><div class="chance-top"><span>ШАНС УСПЕХА</span><b>'+pct(chance)+'%</b></div><div class="chance-track"><i style="width:'+chance+'%"></i></div><div class="chance-foot"><span>● Выигрыш</span><span>● Проигрыш</span></div></div>')+
  '<button class="upgrade-button" data-action="upgrade" '+(busy||!selectedTarget||(mode==="gift"&&!selectedSource)||chance<=0?"disabled":"")+'>'+(busy?"РУЛЕТКА ВРАЩАЕТСЯ…":"УЛУЧШИТЬ  ↗")+'</button>'+
  '<p class="fair-note">Шанс и результат рассчитываются сервером. Рыночные цены обновляются из каталога NFT.</p>'+
 '</section>';
}
function profilePage(){
 if(!state)return '<section class="empty-state"><h2>Профиль недоступен</h2><p>Открой мини-приложение через Telegram.</p></section>';
 const st=state.stats||{},hist=state.history||[],inv=inventory(),wins=Number(st.wins||0),rounds=Number(st.rounds||0);
 let body="";
 if(profileTab==="overview")body='<div class="profile-stats"><div><small>ОБОРОТЫ</small><b>'+fmt(rounds)+'</b></div><div><small>ПОБЕДЫ</small><b>'+fmt(wins)+'</b></div><div><small>ОБОРОТ</small><b>★ '+fmt(st.turnover)+'</b></div><div><small>ВИНРЕЙТ</small><b>'+(rounds?(wins/rounds*100).toFixed(1):"0")+'%</b></div></div><section class="profile-panel"><div class="section-title"><b>ПОСЛЕДНИЕ АПГРЕЙДЫ</b><button data-profile-tab="history">Вся история →</button></div>'+historyList(hist.slice(0,5))+'</section><section class="profile-panel"><div class="section-title"><b>ИНВЕНТАРЬ</b><button data-profile-tab="inventory">Все предметы →</button></div>'+inventoryList(inv.slice(0,5))+'</section>';
 else if(profileTab==="history")body='<section class="profile-panel"><div class="section-title"><b>ИСТОРИЯ</b><span>Последние операции</span></div>'+historyList(hist)+'</section>';
 else body='<section class="profile-panel"><div class="section-title"><b>МОИ ПОДАРКИ</b><span>'+inv.reduce((n,x)=>n+Number(x.quantity||0),0)+' шт.</span></div>'+inventoryList(inv)+'</section><button class="secondary-button" data-action="claim" '+(inv.length?"":"disabled")+'>ЗАПРОСИТЬ ВЫВОД</button>';
 return head("ПРОФИЛЬ","Статистика и предметы")+'<section class="user-card"><div class="user-avatar">◉</div><div><b>'+esc(state.user?.name||"Игрок")+'</b><small>ID '+esc(state.user?.id||"")+'</small></div><strong>★ '+fmt(balance())+'</strong></section><div class="profile-tabs"><button data-profile-tab="overview" class="'+(profileTab==="overview"?"active":"")+'">Обзор</button><button data-profile-tab="history" class="'+(profileTab==="history"?"active":"")+'">История</button><button data-profile-tab="inventory" class="'+(profileTab==="inventory"?"active":"")+'">Инвентарь</button></div>'+body;
}
function historyList(items){if(!items.length)return '<div class="inline-empty">История пока пуста.</div>';return '<div class="history-list">'+items.map(x=>'<div class="history-row"><span class="history-status '+(x.won?"win":"lose")+'">'+(x.won?"✓":"×")+'</span><div><b>'+esc(x.type==="stars"?x.source:giftName(x.source))+' → '+esc(giftName(x.target))+'</b><small>'+esc(x.date||"")+' · '+pct(Number(x.chance||0)*100)+'%</small></div><strong class="'+(x.won?"positive":"negative")+'">'+(x.won?"Успех":"Мимо")+'</strong></div>').join("")+'</div>'}
function inventoryList(items){if(!items.length)return '<div class="inline-empty">Пока нет подарков.</div>';return '<div class="inventory-list">'+items.map(x=>{const g=giftByKey(x.key)||x;return '<div class="inventory-row">'+art(g,"inventory-img")+'<div><b>'+esc(x.name||g.name||x.key)+'</b><small>★ '+fmt(x.value||giftValue(x.key))+'</small></div><strong>×'+fmt(x.quantity)+'</strong></div>'}).join("")+'</div>'}

function gamesPage(){
 if(!state)return '<section class="empty-state"><h2>Открой приложение через Telegram</h2><p>Игры и баланс доступны после запуска через бота.</p></section>';
 const st=state.stats||{};
 return '<section class="welcome-hero"><div class="hero-kicker">GIFTCHANGE ARENA</div><h1>ИГРАЙ.<br><em>ПОЛУЧАЙ.</em></h1><p>Испытай удачу и обменивай подарки на более редкие.</p><div class="hero-balance">★ '+fmt(balance())+' <small>ТВОЙ БАЛАНС</small></div></section>'+
 '<div class="section-title game-section-title"><b>ИГРЫ</b><span>Выбери режим</span></div>'+
 '<div class="game-grid">'+
 '<button class="game-card game-upgrade" data-nav="upgrade"><span class="game-icon">↗</span><small>УЛУЧШЕНИЕ</small><b>Апгрейд</b><p>Обменивай подарки на более ценные</p><strong>ИГРАТЬ →</strong></button>'+
 '<button class="game-card game-wheel" data-nav="wheel"><span class="game-icon">◉</span><small>50 / 50</small><b>Рулетка</b><p>Испытай удачу на игровых звёздах</p><strong>КРУТИТЬ →</strong></button>'+
 '</div>'+
 '<button class="wide-feature" data-nav="cases"><span>🎁</span><div><b>Магазин подарков</b><small>Покупай подарки за игровой баланс</small></div><i>→</i></button>'+
 '<div class="quick-stats"><div><b>'+fmt(st.rounds||0)+'</b><small>ИГР СЫГРАНО</small></div><div><b>'+fmt(st.wins||0)+'</b><small>ПОБЕД</small></div><div><b>'+fmt(inventory().reduce((n,x)=>n+Number(x.quantity||0),0))+'</b><small>ПОДАРКОВ</small></div></div>';
}
function simpleHubPage(kind){
 const data=kind==="tasks"?["ЗАДАНИЯ","Выполняй активности и получай награды","✓","Задания появятся здесь","Система заданий пока подключается."]:["БОНУСЫ","Дополнительные возможности и награды","✦","Бонусы скоро","Раздел подготовлен для бонусной системы. Новые функции появятся после подключения серверной логики."];
 return head(data[0],data[1])+'<section class="coming-panel"><div class="coming-symbol">'+data[2]+'</div><h2>'+data[3]+'</h2><p>'+data[4]+'</p><button class="secondary-button" data-nav="games">ВЕРНУТЬСЯ К ИГРАМ</button></section>';
}
function render(){
 $("#view").innerHTML=page==="games"?gamesPage():page==="upgrade"?upgradePage():page==="profile"?profilePage():page==="wheel"?wheelPage():page==="cases"?marketPage():page==="tasks"?simpleHubPage("tasks"):page==="bonuses"?simpleHubPage("bonuses"):gamesPage();
 $(".tab").forEach(b=>b.classList.toggle("active",b.dataset.nav===page));
}

function wheelPage(){
 if(!state)return '<section class="empty-state"><h2>Открой приложение через Telegram</h2></section>';
 return head("РУЛЕТКА","Поставь игровые ⭐ и испытай удачу")+
 '<section class="upgrade-shell"><div class="roulette-stage" id="rouletteStage"><div class="roulette-labels"><span class="lose-label">ПРОИГРЫШ</span><span class="win-label">ПОБЕДА</span></div><div class="roulette-disc" id="rouletteDisc" style="--chance:50"><div class="roulette-needle" id="rouletteNeedle"><i></i></div><div class="roulette-hub">★</div></div><div class="roulette-caption">50% ПОБЕДА · 50% ПРОИГРЫШ</div></div><div class="stars-input-wrap"><span>★</span><input id="wheelStake" type="number" min="1" max="1000000" value="100" inputmode="numeric"></div><p class="fair-note">Баланс: ★ '+fmt(balance())+' · Победа удваивает ставку</p><button class="upgrade-button" data-action="wheel-spin" '+(busy?"disabled":"")+'>'+(busy?"РУЛЕТКА ВРАЩАЕТСЯ…":"КРУТИТЬ")+'</button></section>';
}
function marketPage(){
 if(!state)return '<section class="empty-state"><h2>Открой приложение через Telegram</h2></section>';
 const items=state.market||[];
 return head("МАГАЗИН ПОДАРКОВ","Покупай подарки за игровые ⭐")+'<section class="profile-panel"><div class="section-title"><b>ТВОЙ БАЛАНС</b><b>★ '+fmt(balance())+'</b></div><div class="catalog-grid">'+items.map(g=>'<article class="catalog-item">'+art(g)+'<b>'+esc(g.name)+'</b><small>★ '+fmt(g.value)+'</small><button class="upgrade-button" data-market-key="'+esc(g.key)+'">КУПИТЬ</button></article>').join("")+'</div></section>';
}
async function runWalletWheel(){
 if(busy)return;
 const stake=Number($("#wheelStake")?.value||0);
 if(!Number.isInteger(stake)||stake<1||stake>1000000)return toast("Ставка от 1 до 1 000 000 ⭐.");
 busy=true;render();
 try{
  const r=await fetch("/api/upgrader/wheel",{method:"POST",headers:apiHeaders(),body:JSON.stringify({stake})}),d=await r.json();
  if(!r.ok)throw new Error(d.error||"Не удалось запустить рулетку.");
  await animateWheel(50,!!d.won);await loadState();
  showModal(d.won?"ПОБЕДА!":"НЕ ПОВЕЗЛО",d.won?"Ты выиграл "+fmt(stake)+" ⭐. Баланс: "+fmt(d.balance)+" ⭐.":"Ставка потеряна. Баланс: "+fmt(d.balance)+" ⭐.");
 }catch(e){toast(e.message||"Ошибка рулетки.")}
 finally{busy=false;render()}
}
async function buyMarketGift(key){
 if(busy)return;
 const item=(state?.market||[]).find(x=>x.key===key);if(!item)return;
 if(!confirm("Купить "+item.name+" за "+fmt(item.value)+" ⭐?"))return;
 try{
  const r=await fetch("/api/upgrader/market/buy",{method:"POST",headers:apiHeaders(),body:JSON.stringify({key,quantity:1})}),d=await r.json();
  if(!r.ok)throw new Error(d.error||"Покупка не удалась.");
  await loadState();showModal("ПОКУПКА УСПЕШНА","Подарок добавлен в инвентарь.");
 }catch(e){toast(e.message||"Ошибка покупки.")}
}
function openPicker(which){picker=which;pickerQuery="";marketDetail=null;detailLoading=false;renderPicker()}
function renderPicker(){
 const root=$("#modalRoot");if(!picker){root.innerHTML="";return}
 if(picker==="source"){
  const items=inventory();
  root.innerHTML='<div class="sheet-backdrop" data-action="close-picker"><section class="picker-sheet"><div class="sheet-handle"></div><div class="sheet-head"><div><h2>Выбрать ставку</h2><p>Твои подарки из инвентаря</p></div><button data-action="close-picker">✕</button></div><div class="sheet-scroll">'+(items.length?'<div class="catalog-grid">'+items.map(x=>{const g=giftByKey(x.key)||x;return '<button class="catalog-item" data-pick-source="'+esc(x.key)+'">'+art(g)+'<b>'+esc(x.name||g.name||x.key)+'</b><small>★ '+fmt(x.value||giftValue(x.key))+' · ×'+fmt(x.quantity)+'</small></button>'}).join("")+'</div>':'<div class="inline-empty">В инвентаре пока нет предметов. Можно поставить звёзды.</div>')+'</div><button class="sheet-secondary" data-mode="stars">Поставить звёзды вместо подарка</button></section></div>';
  return;
 }
 const list=marketDetail?((marketDetail.models||[]).filter(x=>x.key&&Number(x.valueStars)>0)):marketCatalog;
 const title=marketDetail?(marketDetail.gift?.name||"Коллекция"):"NFT-подарки Telegram";
 const subtitle=marketDetail?"Выбери модель по рыночной цене":"Цены и коллекции из маркет-каталога";
 root.innerHTML='<div class="sheet-backdrop" data-action="close-picker"><section class="picker-sheet"><div class="sheet-handle"></div><div class="sheet-head"><div><h2>'+esc(title)+'</h2><p>'+esc(subtitle)+'</p></div><button data-action="close-picker">✕</button></div>'+(marketDetail?'<button class="back-catalog" data-action="catalog-back">← Все коллекции</button>':'<input class="catalog-search" id="catalogSearch" placeholder="Поиск подарка или коллекции…" value="'+esc(pickerQuery)+'">')+'<div class="sheet-scroll">'+(detailLoading?'<div class="inline-empty">Загружаем модели и цены…</div>':list.length?'<div class="catalog-grid">'+list.map(g=>'<button class="catalog-item" '+(marketDetail?'data-pick-target="'+esc(g.key)+'"':'data-collection="'+esc(g.slug)+'"')+'>'+art(g)+'<b>'+esc(g.name)+'</b><small>★ '+fmt(g.valueStars)+' '+(marketDetail?"":"· "+fmt(g.modelsCount||0)+" моделей")+'</small><em>'+esc(g.market||"MARKET")+'</em></button>').join("")+'</div>':'<div class="inline-empty">Пока нет подарков с подтверждённой рыночной ценой.</div>')+'</div><div class="market-source-note">Цены: минимальное предложение на рынке, пересчитанное в ⭐. Источник StarPrice · '+(marketDetail?.updated_at?new Date(marketDetail.updated_at).toLocaleString("ru-RU"):"обновляется автоматически")+'</div></section></div>';
 hydrateCollectionCovers();
}
async function openCollection(slug){
 detailLoading=true;renderPicker();
 try{marketDetail=await fetchMarketDetail(slug);renderPicker()}
 catch(e){detailLoading=false;toast(e.message);renderPicker()}
}
function showModal(title,message){$("#modalRoot").innerHTML='<div class="sheet-backdrop"><section class="result-sheet"><div class="result-symbol">✦</div><h2>'+esc(title)+'</h2><p>'+esc(message)+'</p><button class="upgrade-button" data-action="close-picker">ПОНЯТНО</button></section></div>'}
function animateWheel(chance,won){
 const disc=$("#rouletteDisc"),needle=$("#rouletteNeedle");
 if(!disc||!needle)return Promise.resolve();
 const c=Math.max(.005,Math.min(.95,Number(chance||0)/100));
 const span=c*360, start=180-span/2, end=180+span/2;
 disc.style.setProperty("--green-start",start+"deg");
 disc.style.setProperty("--green-end",end+"deg");
 disc.style.setProperty("--green-size",span+"deg");
 const margin=Math.max(.8,Math.min(3,span*.04));
 const finalAngle=won
  ? start+margin+Math.random()*Math.max(1,span-margin*2)
  : (end+margin+Math.random()*Math.max(1,360-span-margin*2))%360;
 needle.style.transition="none";
 needle.style.transform="translate(-50%,-50%) rotate(0deg)";
 void needle.offsetWidth;
 needle.style.transition="transform 5.4s cubic-bezier(.08,.72,.08,1)";
 needle.style.transform="translate(-50%,-50%) rotate("+(360*9+finalAngle)+"deg)";
 return new Promise(resolve=>setTimeout(resolve,5550));
}
async function runUpgrade(){
 if(busy)return;
 const stake=Number($("#stakeStars")?.value||0);
 const payload=mode==="stars"?{source:"",target:selectedTarget,stakeStars:stake}:{source:selectedSource,target:selectedTarget,stakeStars:0};
 if(!payload.target||(mode==="gift"&&!payload.source))return toast("Сначала выбери ставку и цель.");
 if(mode==="stars"&&(!stake||stake<1||stake>1000000))return toast("Укажи ставку от 1 до 1 000 000 ⭐.");
 busy=true;spinResult={chance:chanceForSelection()};render();
 try{
  const r=await fetch("/api/upgrader/upgrade",{method:"POST",headers:apiHeaders(),body:JSON.stringify(payload)}),d=await r.json();
  if(!r.ok)throw new Error(d.error||"Не удалось выполнить апгрейд.");
  spinResult={...d,chance:Number(d.chance||0)*100};render();await animateWheel(Number(d.chance||0)*100,!!d.won);
  await loadState();
  showModal(d.won?"АПГРЕЙД УДАЛСЯ":"НЕ ПОВЕЗЛО",d.result||(d.won?"Подарок добавлен в инвентарь.":"Ставка не сыграла."));
 }catch(e){toast(e.message||"Ошибка апгрейда.")}
 finally{busy=false;spinResult=null;render()}
}
async function claimInventory(){try{const r=await fetch("/api/upgrader/claim",{method:"POST",headers:apiHeaders(),body:"{}"}),d=await r.json();if(!r.ok)throw new Error(d.error||"Не удалось отправить заявку.");await loadState();showModal("ЗАЯВКА ОТПРАВЛЕНА",d.message||"Заявка отправлена владельцу.")}catch(e){toast(e.message)}}
function chooseMultiplier(mult){
 const source=mode==="stars"?Number($("#stakeStars")?.value||0):giftValue(selectedSource);
 if(!source)return toast("Сначала выбери ставку.");
 const choices=marketCatalog.concat(gifts().filter(g=>!String(g.key).startsWith("market_")).map(g=>({key:g.key,name:g.name,valueStars:g.value}))).filter(g=>Number(g.valueStars||g.value)>source);
 if(!choices.length)return toast("Нет доступных целей дороже ставки.");
 const desired=source*Number(mult);
 choices.sort((a,b)=>Math.abs(Number(a.valueStars||a.value)-desired)-Math.abs(Number(b.valueStars||b.value)-desired));
 selectedTarget=choices[0].key;render();
}
document.addEventListener("click",async e=>{
 const nav=e.target.closest("[data-nav]");if(nav){navTo(nav.dataset.nav);return}
 const tab=e.target.closest("[data-profile-tab]");if(tab){profileTab=tab.dataset.profileTab;render();return}
 const modeBtn=e.target.closest("[data-mode]");if(modeBtn){mode=modeBtn.dataset.mode;render();return}
 const open=e.target.closest("[data-open-picker]");if(open){openPicker(open.dataset.openPicker);return}
 const src=e.target.closest("[data-pick-source]");if(src){selectedSource=src.dataset.pickSource;mode="gift";if(giftValue(selectedTarget)<=giftValue(selectedSource))selectedTarget="";picker=null;render();return}
 const tgt=e.target.closest("[data-pick-target]");if(tgt){selectedTarget=tgt.dataset.pickTarget;picker=null;marketDetail=null;render();return}
 const coll=e.target.closest("[data-market-target]");if(coll){selectedTarget=coll.dataset.marketTarget;render();return}
 const mul=e.target.closest("[data-multiplier]");if(mul){chooseMultiplier(mul.dataset.multiplier);return}
 const act=e.target.closest("[data-action]");if(act){
  if(act.dataset.action==="upgrade")runUpgrade();
  if(act.dataset.action==="wheel-spin")runWalletWheel();
  if(act.dataset.action==="claim")claimInventory();
  if(act.dataset.action==="close-picker"){picker=null;marketDetail=null;$("#modalRoot").innerHTML="";return}
  if(act.dataset.action==="catalog-back"){marketDetail=null;renderPicker();return}
 }
 const marketBuy=e.target.closest("[data-market-key]");if(marketBuy){buyMarketGift(marketBuy.dataset.marketKey);return;}
 const item=e.target.closest(".catalog-item[data-collection]");if(item)openCollection(item.dataset.collection);
});
function navTo(n){nav(n)}
document.addEventListener("input",e=>{
 if(e.target.id==="catalogSearch"){pickerQuery=e.target.value;const q=pickerQuery.toLowerCase();const filtered=marketCatalog.filter(g=>String(g.name||"").toLowerCase().includes(q));const grid=$(".picker-sheet .catalog-grid");if(grid){grid.innerHTML=filtered.map(g=>'<button class="catalog-item" data-collection="'+esc(g.slug)+'">'+art(g)+'<b>'+esc(g.name)+'</b><small>★ '+fmt(g.valueStars)+' · '+fmt(g.modelsCount||0)+' моделей</small><em>'+esc(g.market||"MARKET")+'</em></button>').join("");hydrateCollectionCovers();}}
 if(e.target.id==="stakeStars"){stakeStarsAmount=Number(e.target.value||0);const ch=chanceForSelection(),strong=$(".chance-top b"),bar=$(".chance-track i");if(strong)strong.textContent=pct(ch)+"%";if(bar)bar.style.width=ch+"%";}
});
$("#view").addEventListener("click",e=>{const collection=e.target.closest("[data-collection]");if(collection)openCollection(collection.dataset.collection)});
$("#profileButton").addEventListener("click",()=>nav("profile"));
$("#balanceButton").addEventListener("click",()=>nav("profile"));
if(tg){tg.ready();tg.expand();if(tg.setHeaderColor)tg.setHeaderColor("#171a2d");if(tg.setBackgroundColor)tg.setBackgroundColor("#171a2d")}
render();
(async()=>{await loadCatalog();await loadState()})();

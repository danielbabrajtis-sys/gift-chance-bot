(()=>{"use strict";
const tg=window.Telegram?.WebApp||null;
if(tg){tg.ready();tg.expand()}
const $=s=>document.querySelector(s),$$=s=>[...document.querySelectorAll(s)];
let page="upgrade",state=null,catalog=[],selectedSource="",selectedTarget="",busy=false,stake=1,sourceMode="";
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const money=n=>Number(n||0).toLocaleString("ru-RU");
const headers=()=>({"Content-Type":"application/json","X-Telegram-Init-Data":tg?.initData||""});
async function api(url,body){const r=await fetch(url,{method:body?"POST":"GET",headers:headers(),cache:"no-store",...(body?{body:JSON.stringify(body)}:{})});const d=await r.json().catch(()=>({error:"Ответ сервера не JSON"}));if(!r.ok)throw Error(d.error||("HTTP "+r.status));return d}
function toast(s){const n=document.createElement("div");n.className="toast";n.textContent=s;document.body.append(n);setTimeout(()=>n.remove(),3200)}
const image=x=>x?.image||x?.imageUrl||"";
function art(x,extra=""){
 const fallback=x?.type==="nft"?"💎":(x?.emoji||"🎁");
 if(!image(x))return '<div class="gift-placeholder">'+fallback+'</div>';
 return '<img src="'+esc(image(x))+'" data-fallback="'+esc(x?.imageFallback||"")+'" loading="lazy" alt="" onerror="if(this.dataset.fallback){const f=this.dataset.fallback;this.dataset.fallback=\'\';this.src=f}else{this.style.display=\'none\';this.nextElementSibling.hidden=false}"><div class="gift-placeholder" hidden>'+fallback+'</div>';
}
function giftCard(x,selected=false,baseValue=0){
 const value=Number(x.valueStars||x.value||0),multiple=baseValue>0&&value>baseValue?"x"+(value/baseValue).toFixed(2):"";
 return '<button class="gift '+(selected?'selected':'')+'" data-key="'+esc(x.key||"")+'">'+art(x)+'<b>'+esc(x.name||"Telegram Gift")+'</b><small>'+money(value)+' ⭐</small><em>'+(multiple|| (x.type==="nft"?"Коллекционный NFT":x.type==="stars"?"Звёзды":"Подарок Telegram"))+'</em></button>';
}
function heading(t,p){return '<div class="heading"><h1>'+t+'</h1><p>'+p+'</p></div>'}
function starsTargets(){return [1.2,1.4,1.5,2,2.5].map(multiplier=>({key:"stars_"+String(multiplier),name:"Звёзды ×"+String(multiplier),emoji:"⭐",valueStars:Math.round(Number(stake)*multiplier),type:"stars",targetMultiplier:multiplier}))}
const item=k=>catalog.find(x=>x.key===k)||starsTargets().find(x=>x.key===k)||state?.gifts?.find(x=>x.key===k)||state?.inventory?.find(x=>x.key===k);
function sourceValue(){return sourceMode==="stars"?Number(stake):sourceMode==="gift"?Number(item(selectedSource)?.valueStars||item(selectedSource)?.value||0):0}
function targetValue(x){return Number(x?.valueStars||x?.value||0)}
function chanceFor(x){const a=sourceValue(),b=targetValue(x);return a>0&&b>a?Math.max(.005,Math.min(.95,.96*a/b)):0}
function render(){
 $("#balance").textContent="⭐ "+money(state?.starBalance||0);
 $$(".tab").forEach(b=>b.classList.toggle("active",b.dataset.page===page));
 if(page==="upgrade")upgradePage();
 if(page==="market")marketPage();
 if(page==="profile")profilePage();
}
function updateOdds(){
 const b=item(selectedTarget),chance=chanceFor(b),pct=Math.round(chance*1000)/10;
 const center=$("#chancePercent"),green=$("#chanceWin"),gray=$("#chanceLoss"),multi=$("#chanceMultiple"),play=$("#doUpgrade");
 if(center)center.textContent=b?pct+"%":"—";
 if(green)green.textContent=b?pct+"%":"—";
 if(gray)gray.textContent=b?(100-pct).toFixed(1)+"%":"—";
 if(multi)multi.textContent=b&&sourceValue()>0?"Множитель цели: x"+(targetValue(b)/sourceValue()).toFixed(2)+" · комиссия 4%":"Комиссия сайта — 4%.";
 if(play)play.disabled=!b||!chance||busy||!canPlay();
}
function canPlay(){
 if(!sourceMode)return false;
 if(sourceMode==="stars"){const bal=Number(state?.starBalance||0);return Number.isInteger(stake)&&stake>=1&&stake<=bal&&bal>0}
 return !!item(selectedSource)&&(state.inventory||[]).some(x=>x.key===selectedSource&&x.quantity>0);
}
function upgradePage(){
 const source=item(selectedSource),target=item(selectedTarget),balance=Number(state?.starBalance||0);
 const sourceCard=sourceMode==="stars"
  ?'<div class="source-preview"><b>⭐ '+money(stake)+' звёзд</b><small>Доступно: '+money(balance)+' ⭐</small><input class="field" id="stakeAmount" type="number" min="1" max="'+balance+'" step="1" '+(balance<1?'disabled':'')+' value="'+esc(stake)+'" placeholder="Сумма ставки"></div>'
  :sourceMode==="gift"?'<div class="source-preview">'+(source?art(source):'<div class="gift-placeholder">🎁</div>')+'<b>'+(source?esc(source.name):"Подарок не выбран")+'</b><small>'+(source?money(source.valueStars||source.value)+" ⭐":"Выбери предмет из инвентаря")+'</small></div>'
  :'<div class="source-preview"><b>＋ Выбрать ставку</b><small>Звёздами или подарком из инвентаря</small></div>';
 $("#view").innerHTML=heading("АПГРЕЙД","Выбери ставку и цель. Шанс зависит от стоимости предмета.")
 +'<section class="panel"><div class="duel"><div class="pick source-pick"><small>ТВОЯ СТАВКА</small>'+(sourceCard)+'<button type="button" class="plus" id="sourcePick" aria-label="Выбрать ставку">＋</button></div><div class="arrow">➜</div><button class="pick" id="targetPick"><small>ЦЕЛЬ АПГРЕЙДА</small>'+(target?art(target):'<div class="gift-placeholder">＋</div>')+'<strong>'+(target?esc(target.name):"Выбрать цель")+'</strong><small>'+(target?money(target.valueStars||target.value)+" ⭐":"Подарки и NFT")+'</small></button></div>'
 +'<div class="chance-wrap"><div class="roulette-wrap"><div class="roulette-pointer"></div><div class="chance-dial" id="rouletteWheel" style="--win:'+(chanceFor(target)*360)+'deg;--start:'+(180-chanceFor(target)*180)+'deg"><div class="dial-center"><b id="chancePercent">'+(target?Math.round(chanceFor(target)*1000)/10+"%":"—")+'</b><small>ШАНС ПОБЕДЫ</small></div></div></div><div class="chance-legend"><span><i class="green-dot"></i> ПОБЕДА <b id="chanceWin">'+(target?Math.round(chanceFor(target)*1000)/10+"%":"—")+'</b></span><span><i class="gray-dot"></i> ПРОИГРЫШ <b id="chanceLoss">'+(target?(100-chanceFor(target)*100).toFixed(1)+"%":"—")+'</b></span></div><div class="sub" id="chanceMultiple">'+(target&&sourceValue()>0?"Множитель цели: x"+(targetValue(target)/sourceValue()).toFixed(2)+" · комиссия 4%":"Комиссия сайта — 4%.")+'</div></div>'
 +'<button class="action" id="doUpgrade" '+(!target||!chanceFor(target)||!canPlay()||busy?"disabled":"")+'>'+(sourceMode==="stars"?"УЛУЧШИТЬ ЗА ⭐":"УЛУЧШИТЬ ПОДАРОК")+'</button>'
 +(sourceMode==="stars"&&stake>balance?'<div class="sub error-note">Недостаточно звёзд. Доступно: '+money(balance)+' ⭐. Минимальная ставка — 1 ⭐.</div>':sourceMode==="stars"&&balance<1?'<div class="sub error-note">Баланс пуст. Сначала пополни игровые звёзды.</div>':"")+'</section>';
 if($("#stakeAmount"))$("#stakeAmount").oninput=()=>{const v=Number($("#stakeAmount").value);stake=Number.isFinite(v)?Math.floor(v):0;const box=$("#sourcePick .source-preview b");if(box)box.textContent="⭐ "+money(stake)+" звёзд";const old=$("#rouletteWheel");if(old){const chance=target?chanceFor(target):0;old.style.setProperty("--win",(chance*360)+"deg");old.style.setProperty("--start",(180-chance*180)+"deg")}updateOdds()};
 $("#sourcePick").onclick=openStakePicker;
 $("#targetPick").onclick=()=>{if(!sourceMode){toast("Сначала нажми ＋ и выбери ставку.");return}openCatalog()};
 $("#doUpgrade").onclick=doUpgrade;
}
function modal(title,content){
 $("#modal").innerHTML='<div class="modal-back" id="modalBack"><div class="modal-sheet"><div class="modal-head"><b>'+title+'</b><button id="closeModal" class="balance">✕</button></div>'+content+'</div></div>';
 $("#closeModal").onclick=()=>$("#modal").innerHTML="";
 $("#modalBack").onclick=e=>{if(e.target.id==="modalBack")$("#modal").innerHTML=""};
}
function openStakePicker(){
 const inv=(state.inventory||[]).filter(x=>x.quantity>0);
 const inventory=inv.length?'<div class="section-title">ПРЕДМЕТЫ ИЗ ИНВЕНТАРЯ</div><div class="grid">'+inv.map(x=>giftCard({...item(x.key),...x})).join("")+'</div>':'<div class="empty">Инвентарь пуст. Можно выбрать ставку звёздами.</div>';
 modal("ВЫБОР СТАВКИ",'<button class="action" id="chooseStars">⭐ СТАВКА ЗВЁЗДАМИ</button>'+inventory);
 $("#chooseStars").onclick=()=>{sourceMode="stars";selectedSource="";$("#modal").innerHTML="";render()};
 $$("#modal .gift").forEach(btn=>btn.onclick=()=>{sourceMode="gift";selectedSource=btn.dataset.key;$("#modal").innerHTML="";render()});
}
function targetAllowed(x,base,source){
 const value=targetValue(x);if(value<=base)return false;
 if(sourceMode==="gift"&&source&&isNftKey(source.key)&&isNftKey(x.key))return value>=base+100;
 return true;
}
function isNftKey(key){return String(key||"").startsWith("nft_")||String(key||"").startsWith("nft_market_")||key==="nft"}
function openCatalog(){
 const source=sourceMode==="gift"?item(selectedSource):null,base=sourceValue();
 const all=sourceMode==="stars"?catalog.concat(starsTargets()):catalog;
 const list=all.filter(x=>targetAllowed(x,base,source));
 modal("ВЫБОР ЦЕЛИ",'<input class="field" id="searchGift" placeholder="Поиск подарка или NFT"><div class="grid" id="catalogGrid">'+list.map(x=>giftCard(x,false,base)).join("")+'</div><div class="sub">Подарки Telegram и коллекционные NFT находятся в одном списке. Цены показаны в игровых ⭐.</div>');
 $("#searchGift").oninput=()=>{$$("#catalogGrid .gift").forEach(btn=>{btn.hidden=!btn.textContent.toLowerCase().includes(($("#searchGift").value||"").toLowerCase())})};
 $$("#catalogGrid .gift").forEach(btn=>btn.onclick=()=>{selectedTarget=btn.dataset.key;$("#modal").innerHTML="";render()});
}
async function doUpgrade(){
 if(busy||!canPlay())return;
 busy=true;const button=$("#doUpgrade");if(button)button.disabled=true;
 try{
  const starTarget=sourceMode==="stars"&&selectedTarget.startsWith("stars_");
  const payload=sourceMode==="stars"?(starTarget?{target:"stars",targetMultiplier:Number(selectedTarget.slice(6)),stakeStars:stake}:{target:selectedTarget,stakeStars:stake}):{source:selectedSource,target:selectedTarget,stakeStars:0};
  const d=await api("/api/upgrader/upgrade",payload);
  const wheel=$("#rouletteWheel");
  if(wheel){wheel.style.transition="transform 3s cubic-bezier(.12,.75,.1,1)";wheel.style.transform="rotate("+(1440+(d.won?180:0))+"deg)"}
  await new Promise(resolve=>setTimeout(resolve,3050));
  toast(d.won?"ПОБЕДА! "+(d.result||"Апгрейд успешен."):(d.result||"Не повезло"));
  selectedTarget="";await refresh();
 }catch(e){toast(e.message)}
 finally{busy=false;render()}
}
function marketPage(){
 const regular=catalog.filter(x=>x.type==="regular");
 $("#view").innerHTML=heading("МАРКЕТ","Официальные подарки Telegram за игровые звёзды.")
 +'<div class="market-stats"><span>Подарков за ⭐ <b>'+regular.length+'</b></span></div><input class="field" id="marketSearch" placeholder="Найти подарок"><div class="grid" id="marketGrid">'+regular.map(x=>giftCard(x,false)).join("")+'</div>';
 $("#marketSearch").oninput=()=>{$$("#marketGrid .gift").forEach(btn=>{btn.hidden=!btn.textContent.toLowerCase().includes($("#marketSearch").value.toLowerCase())})};
 $$("#marketGrid .gift").forEach(btn=>btn.onclick=()=>buy(btn.dataset.key));
}
async function buy(key){
 const x=catalog.find(g=>g.key===key);if(!x||!x.canBuy){toast("Этот предмет нельзя купить в магазине.");return}
 modal("КУПИТЬ ПОДАРОК",'<div class="purchase-preview">'+art(x)+'<b>'+esc(x.name)+'</b><span>'+money(x.valueStars)+' ⭐</span></div><button class="action" id="buyConfirm">ПОДТВЕРДИТЬ ПОКУПКУ</button>');
 $("#buyConfirm").onclick=async()=>{try{await api("/api/upgrader/market/buy",{key,quantity:1});$("#modal").innerHTML="";toast("Подарок добавлен в инвентарь");await refresh()}catch(e){toast(e.message)}};
}
function profilePage(){
 const s=state?.stats||{};
 $("#view").innerHTML=heading("ПРОФИЛЬ",esc(state?.user?.name||"Игрок"))
 +'<section class="panel"><div class="section-title">БАЛАНС</div><h1 class="gold">'+money(state?.starBalance)+' ⭐</h1><div class="sub">Раундов: '+money(s.rounds)+' · Побед: '+money(s.wins)+'</div></section>'
 +'<section class="panel"><b>ПРОМОКОД</b><input class="field" id="promoCode" placeholder="Введи промокод"><button class="action" id="redeemPromo">АКТИВИРОВАТЬ</button></section>'
 +'<div class="section-title">ИСТОРИЯ</div><section class="panel">'+((state?.history||[]).map(x=>'<div class="row"><div><b>'+esc(x.source)+' → '+esc(x.target)+'</b><small>'+esc(x.date||"")+'</small></div><b class="'+(x.won?"win":"loss")+'">'+(x.won?"ПОБЕДА":"ПРОИГРЫШ")+'</b></div>').join("")||'<div class="empty">История пока пуста</div>')+'</section>';
 $("#redeemPromo").onclick=async()=>{try{const d=await api("/api/upgrader/promo/redeem",{code:$("#promoCode").value});toast("Начислено "+money(d.amount)+" ⭐");await refresh()}catch(e){toast(e.message)}};
}
async function loadCatalog(){
 const d=await api("/api/upgrader/catalog");
 catalog=(d.gifts||[]).filter(x=>x.key&&Number(x.valueStars)>0);
 if(!catalog.length)throw Error("Каталог подарков пока недоступен.");
}
async function refresh(){state=await api("/api/upgrader/state");render()}
async function init(){
 try{await loadCatalog();await refresh()}
 catch(e){$("#view").innerHTML='<div class="error"><b>Не удалось открыть апгрейдер</b><br>'+esc(e.message)+'</div>';console.error(e)}
}
$$(".tab").forEach(btn=>btn.onclick=()=>{page=btn.dataset.page;render()});
init();
})();
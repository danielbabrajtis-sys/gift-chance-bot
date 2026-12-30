(()=>{"use strict";
const tg=window.Telegram?.WebApp||null;
if(tg){tg.ready();tg.expand()}
const $=s=>document.querySelector(s),$$=s=>[...document.querySelectorAll(s)];
let page="upgrade",state=null,catalog=[],selectedSource="",selectedTarget="",busy=false,stake=100,upgradeMode="stars",adminState=null;
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const money=n=>Number(n||0).toLocaleString("ru-RU");
const headers=()=>({"Content-Type":"application/json","X-Telegram-Init-Data":tg?.initData||""});
async function api(url,body){const r=await fetch(url,{method:body?"POST":"GET",headers:headers(),cache:"no-store",...(body?{body:JSON.stringify(body)}:{})});const d=await r.json().catch(()=>({error:"Ответ сервера не JSON"}));if(!r.ok)throw Error(d.error||("HTTP "+r.status));return d}
function toast(s){const n=document.createElement("div");n.className="toast";n.textContent=s;document.body.append(n);setTimeout(()=>n.remove(),3200)}
function starTargetItems(){return [1.2,1.4,1.5,2,2.5].map(multiplier=>({key:"stars_"+String(multiplier),name:"Звёзды ×"+String(multiplier)+"",emoji:"⭐",valueStars:Math.round(Number(stake)*multiplier),type:"stars",targetMultiplier:multiplier,canBuy:false}))}
const item=k=>catalog.find(x=>x.key===k)||starTargetItems().find(x=>x.key===k)||state?.gifts?.find(x=>x.key===k)||state?.inventory?.find(x=>x.key===k);
const image=x=>x?.image||x?.imageUrl||"";
function art(x){return image(x)?'<img src="'+esc(image(x))+'" loading="lazy" alt="">':'<div class="gift-placeholder">'+esc(x?.emoji||"🎁")+'</div>'}
function giftCard(x,selected=false,mode="view",baseValue=0){
 const value=Number(x.valueStars||x.value||0),multiple=baseValue>0&&value>baseValue?"x"+(value/baseValue).toFixed(2):"";
 return '<button class="gift '+(selected?'selected':'')+'" data-key="'+esc(x.key||"")+'" '+(mode==="disabled"?'disabled':'')+'>'+art(x)+'<b>'+esc(x.name||"Telegram Gift")+'</b><small>'+money(value)+' ⭐</small><em>'+(multiple|| (x.type==="nft"?"Коллекционный NFT":x.type==="stars"?"Звёздный приз":"Подарок Telegram"))+'</em></button>';
}
function heading(t,p){return '<div class="heading"><h1>'+t+'</h1><p>'+p+'</p></div>'}
function chanceFor(a,b){
 if(!b)return 0;
 const av=upgradeMode==="stars"?Number(stake):Number(a?.valueStars||a?.value||0);
 const bv=Number(b.valueStars||b.value||0);
 return av>0&&bv>av?Math.max(.005,Math.min(.95,.96*av/bv)):0;
}
function render(){
 $("#balance").textContent="⭐ "+money(state?.starBalance||0);
 $$(".tab").forEach(b=>b.classList.toggle("active",b.dataset.page===page));
 if(page==="upgrade")upgradePage();
 if(page==="market")marketPage();
 if(page==="profile")profilePage();
}
function upgradePage(){
 const a=item(selectedSource),b=item(selectedTarget),chance=chanceFor(a,b),pct=Math.round(chance*1000)/10;
 const balance=Number(state?.starBalance||0),sourceValue=upgradeMode==="stars"?Number(stake):Number(a?.valueStars||a?.value||0);
 const canPlay=upgradeMode==="stars"?stake>0&&stake<=balance:!!a&&(state.inventory||[]).some(x=>x.key===selectedSource&&x.quantity>0);
 const left=upgradeMode==="stars"
  ?'<div class="pick"><small>СТАВКА ИЗ БАЛАНСА</small><strong style="font-size:24px;color:var(--gold)">⭐ '+money(stake)+'</strong><input class="field" id="stakeAmount" type="number" min="1" max="1000000" step="1" value="'+esc(stake)+'" placeholder="Сумма в звёздах"><small>Доступно: '+money(balance)+' ⭐</small></div>'
  :'<button class="pick" id="sourcePick"><small>ТВОЙ ПРЕДМЕТ</small>'+(a?art(a):"＋")+'<strong>'+(a?esc(a.name):"Выбрать предмет")+'</strong><small>'+(a?money(a.valueStars||a.value)+" ⭐":"Из инвентаря")+'</small></button>';
 $("#view").innerHTML=heading("АПГРЕЙД","Выбери ставку или предмет и цель из общего каталога подарков и NFT.")
 +'<div class="tabs"><button class="'+(upgradeMode==="stars"?"active":"")+'" data-mode="stars">Ставка ⭐</button><button class="'+(upgradeMode==="gift"?"active":"")+'" data-mode="gift">Мой подарок</button></div>'
 +'<section class="panel"><div class="duel">'+left+'<div class="arrow">➜</div><button class="pick" id="targetPick"><small>ЦЕЛЬ АПГРЕЙДА</small>'+(b?art(b):"＋")+'<strong>'+(b?esc(b.name):"Выбрать подарок / NFT")+'</strong><small>'+(b?money(b.valueStars||b.value)+" ⭐":"Общий каталог")+'</small></button></div>'
 +'<div class="chance-wrap"><div class="chance-dial" style="--win:'+(chance*360)+'deg"><div class="dial-pointer" id="dialPointer"></div><div class="dial-center"><b>'+(a||upgradeMode==="stars"?b?pct+"%":"—":"—")+'</b><small>ШАНС</small></div></div><div class="chance-legend"><span><i class="green-dot"></i> ПОБЕДА '+(b&&sourceValue>0&&b.valueStars>sourceValue?pct+"%":"—")+'</span><span><i class="gray-dot"></i> ПРОИГРЫШ '+(b&&chance>0?(100-pct).toFixed(1)+"%":"—")+'</span></div><div class="sub">'+(b&&sourceValue>0?"Множитель цели: x"+(Number(b.valueStars||b.value)/sourceValue).toFixed(2)+" · комиссия сайта 4%":"Шанс рассчитывается по стоимости ставки и цели. Комиссия сайта — 4%.")+'</div></div>'
 +'<button class="action" id="doUpgrade" '+(!b||!chance||!canPlay||busy?"disabled":"")+'>'+(upgradeMode==="stars"?"УЛУЧШИТЬ ЗА ⭐":"УЛУЧШИТЬ ПОДАРОК")+'</button>'
 +(upgradeMode==="stars"&&stake>balance?'<div class="sub">Недостаточно звёзд на балансе.</div>':"")+'</section>'
 +(upgradeMode==="gift"?'<div class="section-title">МОЙ ИНВЕНТАРЬ</div><div class="grid">'+(state.inventory||[]).filter(x=>x.quantity>0).map(x=>giftCard({...item(x.key),...x},x.key===selectedSource)).join("")+'</div>':"");
 $$("[data-mode]").forEach(btn=>btn.onclick=()=>{upgradeMode=btn.dataset.mode;selectedTarget="";render()});
 if($("#stakeAmount"))$("#stakeAmount").onchange=()=>{const n=Math.floor(Number($("#stakeAmount").value));stake=Math.max(1,Math.min(1000000,n||1));if(b&&Number(b.valueStars||b.value)<=stake)selectedTarget="";render()};
 if($("#sourcePick"))$("#sourcePick").onclick=openInventory;
 $("#targetPick").onclick=openCatalog;
 $$(".gift").forEach(btn=>btn.onclick=()=>{selectedSource=btn.dataset.key;render()});
 $("#doUpgrade").onclick=doUpgrade;
}
function modal(title,content){
 $("#modal").innerHTML='<div class="modal-back" id="modalBack"><div class="modal-sheet"><div class="modal-head"><b>'+title+'</b><button id="closeModal" class="balance">✕</button></div>'+content+'</div></div>';
 $("#closeModal").onclick=()=>$("#modal").innerHTML="";
 $("#modalBack").onclick=e=>{if(e.target.id==="modalBack")$("#modal").innerHTML=""};
}
function openInventory(){
 const list=(state.inventory||[]).filter(x=>x.quantity>0);
 modal("ТВОЙ ИНВЕНТАРЬ",list.length?'<div class="grid">'+list.map(x=>giftCard({...item(x.key),...x})).join("")+'</div>':'<div class="empty">Инвентарь пуст</div>');
 $$("#modal .gift").forEach(btn=>btn.onclick=()=>{selectedSource=btn.dataset.key;$("#modal").innerHTML="";render()});
}
function targetAllowed(x,baseValue,source){
 const value=Number(x.valueStars||x.value||0);
 if(value<=baseValue)return false;
 if(upgradeMode==="gift"&&source&&(String(source.key).startsWith("nft_")||source.key==="nft")&&(String(x.key).startsWith("nft_")||x.key==="nft"))return value>=baseValue+100;
 return true;
}
function openCatalog(){
 const source=upgradeMode==="gift"?item(selectedSource):null;
 const baseValue=upgradeMode==="stars"?Number(stake):Number(source?.valueStars||source?.value||0);
 const allTargets=upgradeMode==="stars"?catalog.concat(starTargetItems()):catalog;
 const list=allTargets.filter(x=>Number(x.valueStars)>0&&targetAllowed(x,baseValue,source));
 modal("ОБЩИЙ КАТАЛОГ ЦЕЛЕЙ",'<input class="field" id="searchGift" placeholder="Поиск подарка или NFT"><div class="grid" id="catalogGrid">'+list.map(x=>giftCard(x,false,"view",baseValue)).join("")+'</div><div class="sub">Официальные подарки Telegram и NFT-модели показаны вместе. Цена цели — в игровых ⭐.</div>');
 $("#searchGift").oninput=()=>{$$("#catalogGrid .gift").forEach(btn=>{btn.hidden=!btn.textContent.toLowerCase().includes(($("#searchGift").value||"").toLowerCase())})};
 $$("#catalogGrid .gift").forEach(btn=>btn.onclick=()=>{selectedTarget=btn.dataset.key;$("#modal").innerHTML="";render()});
}
async function doUpgrade(){
 if(busy)return;
 busy=true;$("#doUpgrade").disabled=true;
 try{
  const starTarget=upgradeMode==="stars"&&selectedTarget.startsWith("stars_");
  const payload=upgradeMode==="stars"?(starTarget?{target:"stars",targetMultiplier:Number(selectedTarget.slice(6)),stakeStars:stake}:{target:selectedTarget,stakeStars:stake}):{source:selectedSource,target:selectedTarget,stakeStars:0};
  const d=await api("/api/upgrader/upgrade",payload);
  const p=$("#dialPointer");
  if(p){p.style.transition="transform 3s cubic-bezier(.12,.75,.1,1)";p.style.transform="translate(-50%,-100%) rotate("+(1440+(d.won?15:-15))+"deg)"}
  await new Promise(resolve=>setTimeout(resolve,3050));
  toast(d.won?"ПОБЕДА! "+(d.result||"Подарок улучшен."):(d.result||"Не повезло"));
  selectedTarget="";await refresh();
 }catch(e){toast(e.message)}
 finally{busy=false;render()}
}
function marketPage(){
 const regular=catalog.filter(x=>x.type==="regular");
 $("#view").innerHTML=heading("МАРКЕТ","Официальные подарки Telegram за игровые звёзды.")
 +'<div class="market-stats"><span>Подарков за ⭐ <b>'+regular.length+'</b></span></div><input class="field" id="marketSearch" placeholder="Найти подарок"><div class="grid" id="marketGrid">'+regular.map(x=>giftCard(x,false,x.canBuy?"view":"disabled")).join("")+'</div>';
 const apply=()=>{$$("#marketGrid .gift").forEach(btn=>{btn.hidden=!btn.textContent.toLowerCase().includes($("#marketSearch").value.toLowerCase())})};
 $("#marketSearch").oninput=apply;
 $$("#marketGrid .gift:not(:disabled)").forEach(btn=>btn.onclick=()=>buy(btn.dataset.key));
}
async function buy(key){
 const x=item(key);if(!x||!x.canBuy){toast("Этот предмет нельзя купить в магазине.");return}
 modal("КУПИТЬ ПОДАРОК",'<div class="purchase-preview">'+art(x)+'<b>'+esc(x.name)+'</b><span>'+money(x.valueStars)+' ⭐</span></div><button class="action" id="buyConfirm">ПОДТВЕРДИТЬ ПОКУПКУ</button>');
 $("#buyConfirm").onclick=async()=>{try{await api("/api/upgrader/market/buy",{key,quantity:1});$("#modal").innerHTML="";toast("Подарок добавлен в инвентарь");await refresh()}catch(e){toast(e.message)}};
}
function profilePage(){
 const s=state?.stats||{};
 const admin=adminState?'<div class="section-title">УПРАВЛЕНИЕ ВЛАДЕЛЬЦА</div><section class="panel"><b>АДМИН-ФУНКЦИИ</b><div class="sub">Доступно только владельцу и его личным аккаунтам. Играть можно в обычных вкладках.</div><input class="field" id="adminGrantId" placeholder="@username или Telegram ID"><input class="field" id="adminGrantAmount" type="number" min="1" placeholder="Количество ⭐"><button class="action" id="adminGrantStars">ВЫДАТЬ ЗВЁЗДЫ</button><div class="divider"></div><input class="field" id="adminGiftId" placeholder="@username или Telegram ID"><select class="field" id="adminGiftKey">'+catalog.filter(x=>x.type==="regular").map(x=>'<option value="'+esc(x.key)+'">'+esc(x.name)+' · '+money(x.valueStars)+' ⭐</option>').join("")+'</select><input class="field" id="adminGiftQty" type="number" min="1" max="100" value="1"><button class="action" id="adminGrantGift">ВЫДАТЬ ПОДАРОК</button><div class="divider"></div><input class="field" id="adminPromoCode" maxlength="24" placeholder="Название промокода"><input class="field" id="adminPromoAmount" type="number" min="1" placeholder="Награда в ⭐"><input class="field" id="adminPromoLimit" type="number" min="1" placeholder="Лимит активаций"><button class="action" id="adminCreatePromo">СОЗДАТЬ ПРОМОКОД</button><div class="sub">Созданные промокоды:</div>'+(adminState.promos||[]).map(x=>'<div class="row"><div><b>'+esc(x.code)+'</b><small>'+money(x.amount)+' ⭐ · '+x.uses+'/'+x.max_uses+'</small></div></div>').join("")+'</section>':'';
 $("#view").innerHTML=heading("ПРОФИЛЬ",esc(state?.user?.name||"Игрок"))
 +'<section class="panel"><div class="section-title">БАЛАНС</div><h1 class="gold">'+money(state?.starBalance)+' ⭐</h1><div class="sub">Раундов: '+money(s.rounds)+' · Побед: '+money(s.wins)+'</div></section>'
 +'<section class="panel"><b>ПРОМОКОД</b><input class="field" id="promoCode" placeholder="Введи промокод"><button class="action" id="redeemPromo">АКТИВИРОВАТЬ</button></section>'
 +'<div class="section-title">ИСТОРИЯ</div><section class="panel">'+((state?.history||[]).map(x=>'<div class="row"><div><b>'+esc(x.source)+' → '+esc(x.target)+'</b><small>'+esc(x.date||"")+'</small></div><b class="'+(x.won?"win":"loss")+'">'+(x.won?"ПОБЕДА":"ПРОИГРЫШ")+'</b></div>').join("")||'<div class="empty">История пока пуста</div>')+'</section>'+admin;
 $("#redeemPromo").onclick=async()=>{try{const d=await api("/api/upgrader/promo/redeem",{code:$("#promoCode").value});toast("Начислено "+money(d.amount)+" ⭐");await refresh()}catch(e){toast(e.message)}};
 if(adminState){
  $("#adminGrantStars").onclick=async()=>{try{await api("/api/upgrader/admin/action",{action:"grant_stars",userId:$("#adminGrantId").value,amount:$("#adminGrantAmount").value});toast("Звёзды выданы");adminState=await api("/api/upgrader/admin/state");profilePage()}catch(e){toast(e.message)}};
  $("#adminGrantGift").onclick=async()=>{try{await api("/api/upgrader/admin/action",{action:"grant_gift",userId:$("#adminGiftId").value,key:$("#adminGiftKey").value,quantity:$("#adminGiftQty").value});toast("Подарок выдан");adminState=await api("/api/upgrader/admin/state");profilePage()}catch(e){toast(e.message)}};
  $("#adminCreatePromo").onclick=async()=>{try{await api("/api/upgrader/admin/action",{action:"create_promo",code:$("#adminPromoCode").value,amount:$("#adminPromoAmount").value,maxUses:$("#adminPromoLimit").value});toast("Промокод создан");adminState=await api("/api/upgrader/admin/state");profilePage()}catch(e){toast(e.message)}};
 }
}
async function loadCatalog(){
 const d=await api("/api/upgrader/catalog");
 catalog=(d.gifts||[]).filter(x=>x.key&&Number(x.valueStars)>0);
 if(!catalog.length)throw Error("Каталог подарков пока недоступен.");
}
async function refresh(){state=await api("/api/upgrader/state");render()}
async function init(){
 try{
  try{adminState=await api("/api/upgrader/admin/state")}catch(_e){adminState=null}
  await loadCatalog();await refresh();
 }catch(e){$("#view").innerHTML='<div class="error"><b>Не удалось открыть апгрейдер</b><br>'+esc(e.message)+'</div>';console.error(e)}
}
$$(".tab").forEach(btn=>btn.onclick=()=>{page=btn.dataset.page;render()});
init();
})();
(()=>{"use strict";
const tg=window.Telegram?.WebApp||null;
if(tg){tg.ready();tg.expand()}
const $=s=>document.querySelector(s),$$=s=>[...document.querySelectorAll(s)];
let page="upgrade",state=null,catalog=[],catalogUpdatedAt="",catalogRefreshing=false,catalogRetryTimer=null,selectedSource="",selectedSources=[],selectedUnitIds=[],selectedTarget="",busy=false,fastSpin=false,caseOpening=false,stake=1,sourceMode="",targetKind="all",targetMultiplier="all",marketCart={};
const preloadedImages=new Map();
const tgUser=tg?.initDataUnsafe?.user||{};
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const money=n=>Number(n||0).toLocaleString("ru-RU");
const headers=()=>({"Content-Type":"application/json","X-Telegram-Init-Data":tg?.initData||""});
async function api(url,body){const r=await fetch(url,{method:body?"POST":"GET",headers:headers(),cache:"no-store",...(body?{body:JSON.stringify(body)}:{})});const d=await r.json().catch(()=>({error:"Ответ сервера не JSON"}));if(!r.ok)throw Error(d.error||("HTTP "+r.status));return d}
function toast(s){const n=document.createElement("div");n.className="toast";n.textContent=s;document.body.append(n);setTimeout(()=>n.remove(),3200)}
const image=x=>x?.image||x?.imageUrl||"";
function warmImage(x){const url=image(x);if(!url)return Promise.resolve(null);if(preloadedImages.has(url))return preloadedImages.get(url);const promise=new Promise(resolve=>{const img=new Image();img.decoding="async";img.onload=async()=>{try{if(img.decode)await img.decode()}catch(_){}resolve(img)};img.onerror=()=>resolve(null);img.src=url;if(img.complete&&img.naturalWidth>0)resolve(img)});preloadedImages.set(url,promise);return promise}
async function preloadNftImages(onProgress=()=>{}){const urls=[...new Set(catalog.filter(isNft).map(image).filter(Boolean))];let index=0,done=0;onProgress(0,urls.length);const worker=async()=>{while(index<urls.length){const url=urls[index++];await warmImage({image:url});done++;onProgress(done,urls.length)}};await Promise.all(Array.from({length:Math.min(6,urls.length)},worker));onProgress(urls.length,urls.length)}
function isNft(x){return String(x?.key||"").startsWith("nft_")||x?.key==="nft"||x?.type==="nft"}
function randomCatalogTeaser(count=25){
 const sample=[];let seen=0;
 for(const gift of catalog){
  if(gift.type!=="regular"&&!isNft(gift))continue;
  const entry={...gift,type:isNft(gift)?"nft":"gift"};
  if(sample.length<count)sample.push(entry);
  else{const index=Math.floor(Math.random()*(seen+1));if(index<count)sample[index]=entry}
  seen++;
 }
 return sample;
}
function art(x,showImage=true){
 const fallback='<div class="gift-art-placeholder" aria-hidden="true"></div>';
 if(!showImage||!image(x))return fallback;
 return '<img src="'+esc(image(x))+'" data-fallback="'+esc(x?.imageFallback||"")+'" loading="lazy" decoding="async" alt="" onerror="if(this.dataset.fallback){const f=this.dataset.fallback;this.dataset.fallback=\'\';this.src=f}else{this.style.display=\'none\';this.nextElementSibling.hidden=false}">'+fallback.replace('gift-art-placeholder"','gift-art-placeholder" hidden');
}
function giftCard(x,selected=false,baseValue=0){
 const value=Number(x.valueStars||x.value||0),multiple=baseValue>0&&value>baseValue?"x"+(value/baseValue).toFixed(2):"";
 const detail=multiple||(isNft(x)?"":x.type==="stars"?"Звёзды":"Подарок");
 return '<button type="button" class="gift '+(selected?'selected':'')+'" data-key="'+esc(x.key||"")+'"'+(x.unitId?' data-unit-id="'+esc(x.unitId)+'"':"")+'>'+art(x,true)+'<b>'+esc(x.name||"Telegram Gift")+'</b><small>'+money(value)+' ⭐</small>'+(detail?'<em>'+detail+'</em>':"")+'</button>';
}
function heading(t){return '<div class="heading"><h1>'+t+'</h1></div>'}
function starsTargets(){return [1.2,1.5,2,3].map(multiplier=>({key:"stars_"+String(multiplier),name:"Звёзды ×"+String(multiplier),emoji:"⭐",valueStars:Math.ceil(Number(stake)*multiplier),type:"stars",targetMultiplier:multiplier}))}
const item=k=>catalog.find(x=>x.key===k)||starsTargets().find(x=>x.key===k)||(sourceMode==="stars"&&String(k||"").startsWith("stars_")?(()=>{const mult=Number(String(k).slice(6));return Number.isFinite(mult)&&mult>=1.2?{key:k,name:"Звёзды ×"+mult,emoji:"⭐",valueStars:Math.ceil(Number(stake)*mult),type:"stars",targetMultiplier:mult}:null})():null)||state?.gifts?.find(x=>x.key===k)||state?.inventory?.find(x=>x.key===k);
function sourceValue(){return sourceMode==="stars"?Number(stake):sourceMode==="gift"?selectedSources.reduce((s,k)=>s+Number(item(k)?.valueStars||item(k)?.value||0),0):0}
function targetValue(x){return Number(x?.valueStars||x?.value||0)}
function multiplierCandidate(multiplier){const base=sourceValue();if(!base)return null;const source=sourceMode==="gift"?item(selectedSource):null;const pool=(sourceMode==="stars"?catalog.concat(starsTargets()):catalog).filter(x=>targetAllowed(x,base,source));return pool.filter(x=>{const ratio=targetValue(x)/base;return ratio>=multiplier*.90&&ratio<=multiplier*1.10}).sort((a,b)=>Math.abs(targetValue(a)/base-multiplier)-Math.abs(targetValue(b)/base-multiplier))[0]||null}
function chooseMultiplier(multiplier){const target=multiplierCandidate(multiplier);if(!target){toast("Нет подарка с подходящим множителем ×"+multiplier);return}selectedTarget=target.key;render()}
function chanceFor(x){const a=sourceValue(),b=targetValue(x);return a>0&&b>a?Math.min(.95,.96*a/b):0}
function chanceLabel(chance){const pct=chance*100;return pct<0.01?pct.toFixed(4)+"%":pct<1?pct.toFixed(3)+"%":pct.toFixed(1)+"%"}
function updateHeader(){
 $("#balance").textContent="⭐ "+money(state?.starBalance||0);
 const avatar=$("#userAvatar"),fallback=$("#avatarFallback");
 if(avatar&&fallback){
  if(tgUser.photo_url){avatar.src=tgUser.photo_url;avatar.hidden=false;fallback.hidden=true}
  else{avatar.hidden=true;fallback.hidden=false;fallback.textContent=String(tgUser.first_name||tgUser.username||"U").trim().charAt(0).toUpperCase()||"U"}
 }
 const trigger=$("#avatarMenuTrigger"),menu=$("#avatarMenu");
 if(trigger&&menu&&!trigger.dataset.bound){
  trigger.dataset.bound="1";
  trigger.onclick=()=>{menu.hidden=!menu.hidden;trigger.setAttribute("aria-expanded",String(!menu.hidden))};
  document.addEventListener("click",event=>{if(!event.target.closest(".header-user")){menu.hidden=true;trigger.setAttribute("aria-expanded","false")}});
  $$("[data-header-action]").forEach(button=>button.onclick=()=>{
   const action=button.dataset.headerAction;menu.hidden=true;page="profile";render();
   if(action==="topup"||action==="withdraw")setTimeout(()=>document.getElementById(action==="topup"?"topupPanel":"withdrawPanel")?.scrollIntoView({behavior:"smooth",block:"center"}),80);
  });
 }
}
function render(){
 updateHeader();
 const moderatorTab=$("#moderatorCaseTab");
 if(moderatorTab)moderatorTab.hidden=!state?.isModerator;
 if(page==="moderatorCase"&&!state?.isModerator)page="case";
 $$(".tab").forEach(b=>b.classList.toggle("active",b.dataset.page===page));
 if(page==="upgrade")upgradePage();
 if(page==="case")casePage();
 if(page==="moderatorCase")moderatorCasePage();
 if(page==="inventory")inventoryPage();
 if(page==="market")marketPage();
 if(page==="profile")profilePage();
}
function updateOdds(){
 const b=item(selectedTarget),chance=chanceFor(b),pct=chanceLabel(chance);
 const center=$("#chancePercent"),green=$("#chanceWin"),gray=$("#chanceLoss"),play=$("#doUpgrade"),wheel=$("#rouletteWheel"),targetLabel=$("#targetPick small");
 if(wheel){wheel.style.setProperty("--win",(chance*360)+"deg");wheel.style.setProperty("--start",(-chance*180)+"deg")}
 if(targetLabel&&b)targetLabel.textContent=money(targetValue(b))+" ⭐";
 if(center)center.textContent=b?pct:"—";
 if(green)green.textContent=b?pct:"—";
 if(gray)gray.textContent=b?chanceLabel(1-chance):"—";
 if(play)play.disabled=!b||!chance||busy||!canPlay();
}
function canPlay(){
 if(!sourceMode)return false;
 if(sourceMode==="stars"){const bal=Number(state?.starBalance||0);return Number.isInteger(stake)&&stake>=1&&stake<=bal&&bal>0}
 return selectedSources.length>0&&selectedSources.length<=5&&selectedSources.every(k=>(state.inventory||[]).some(x=>x.key===k&&x.quantity>0));
}
function upgradePage(){
 const source=item(selectedSource),target=item(selectedTarget),balance=Number(state?.starBalance||0);
 const sourceCard=sourceMode==="stars"
  ?'<div class="source-preview"><b>⭐ '+money(stake)+'</b><input class="field" id="stakeAmount" type="number" min="1" max="'+balance+'" step="1" '+(balance<1?'disabled':'')+' value="'+esc(stake)+'" placeholder="Сумма"><input class="stake-range" id="stakeSlider" type="range" min="1" max="'+Math.max(1,balance)+'" step="1" '+(balance<1?'disabled':'')+' value="'+Math.min(Math.max(1,stake),Math.max(1,balance))+'"></div>'
  :sourceMode==="gift"?'<div class="source-preview"><b>'+selectedSources.length+' / 5 ПОДАРКОВ</b><small>'+money(sourceValue())+' ⭐ ОБЩАЯ СТАВКА</small><div>'+selectedSources.map(k=>esc(item(k)?.name||k)).join(" · ")+'</div></div>'
  :'<div class="source-preview"><b>Выбрать ставку</b></div>';
 $("#view").innerHTML=heading("АПГРЕЙД")
 +'<section class="panel"><div class="duel"><div class="pick source-pick" id="sourcePick"><span class="pick-label">ВАША СТАВКА</span>'+(sourceMode?sourceCard:'<div class="gift-placeholder">＋</div>')+'</div><button class="pick target-pick" id="targetPick"><span class="pick-label">ЖЕЛАЕМАЯ ЦЕЛЬ</span>'+(target?art(target):'<div class="gift-placeholder">＋</div>')+'<strong>'+(target?esc(target.name):"Выбрать подарок")+'</strong><small>'+(target?money(target.valueStars||target.value)+" ⭐":"Каталог подарков") +'</small>'+(target?'<em class="target-ratio">×'+(targetValue(target)/Math.max(1,sourceValue())).toFixed(2)+'</em>':"")+'</button></div>'
 +'<div class="quick-multipliers"><div class="quick-title">БЫСТРЫЙ ВЫБОР МНОЖИТЕЛЯ</div><div class="quick-row">'+[1.2,1.5,2,3].map(m=>'<button class="quick-multiplier '+(target&&Math.abs(targetValue(target)/Math.max(1,sourceValue())-m)<=m*.10?"active":"") +'" data-multiplier="'+m+'" '+(!multiplierCandidate(m)?"disabled":"")+'><b>×'+m+'</b><small>'+(multiplierCandidate(m)?"Подобрать цель":"Нет цели") +'</small></button>').join("")+'</div><div class="custom-multiplier"><input class="field" id="customMultiplier" type="number" min="1.2" max="1000" step="0.01" placeholder="Например, 2.75"><button class="small-action" id="applyCustomMultiplier">ПРИМЕНИТЬ ×</button></div></div>'
 +'<div class="chance-wrap"><div class="roulette-wrap"><div class="chance-dial" id="rouletteWheel" style="--win:'+(chanceFor(target)*360)+'deg;--start:'+(-chanceFor(target)*180)+'deg"><div class="dial-center"><b id="chancePercent">'+(target?chanceLabel(chanceFor(target)):"—")+'</b><small>ШАНС</small></div></div><div class="roulette-pointer-wrapper" id="roulettePointer" aria-hidden="true"><span class="roulette-pointer-head"></span></div></div><div class="chance-legend"><span><i class="green-dot"></i> <b id="chanceWin">'+(target?chanceLabel(chanceFor(target)):"—")+'</b></span><span><i class="gray-dot"></i> <b id="chanceLoss">'+(target?chanceLabel(1-chanceFor(target)):"—")+'</b></span></div></div>'
 +'<button class="action" id="doUpgrade" '+(!target||!chanceFor(target)||!canPlay()||busy?"disabled":"")+'>'+(sourceMode==="stars"?"АПГРЕЙД ЗА ⭐":"АПГРЕЙД")+'</button>'
 +'<button type="button" class="quick-spin" id="quickSpin" '+(!target||!chanceFor(target)||!canPlay()||busy?"disabled":"")+'>⚡ БЫСТРЫЙ ПРОКРУТ</button>'
 +(sourceMode==="stars"&&stake>balance?'<div class="sub error-note">Недостаточно ⭐</div>':"")+'</section>';
 if($("#stakeAmount")){
  const syncStake=value=>{const v=Number(value);stake=Number.isFinite(v)?Math.max(1,Math.min(balance,Math.floor(v))):1;$("#stakeAmount").value=String(stake);if($("#stakeSlider"))$("#stakeSlider").value=String(stake);const label=$(".source-preview b");if(label)label.textContent="⭐ "+money(stake);updateOdds()};
  $("#stakeAmount").onclick=e=>e.stopPropagation();$("#stakeAmount").oninput=()=>syncStake($("#stakeAmount").value);
  if($("#stakeSlider")){$("#stakeSlider").onclick=e=>e.stopPropagation();$("#stakeSlider").oninput=()=>syncStake($("#stakeSlider").value)}
 }
 $("#sourcePick").onclick=()=>openStakePicker();
 $("#targetPick").onclick=()=>{if(!sourceMode){toast("Сначала выбери ставку");return}openCatalog()};
 $$(".quick-multiplier").forEach(btn=>btn.onclick=()=>chooseMultiplier(Number(btn.dataset.multiplier)));
 $("#applyCustomMultiplier").onclick=chooseCustomMultiplier;
 $("#customMultiplier").onkeydown=e=>{if(e.key==="Enter")chooseCustomMultiplier()};
 $("#doUpgrade").onclick=doUpgrade;
 $("#quickSpin").onclick=()=>{fastSpin=true;doUpgrade()};
}
function modal(title,content){
 $("#modal").innerHTML='<div class="modal-back" id="modalBack"><div class="modal-sheet"><div class="modal-head"><b>'+title+'</b><button id="closeModal" class="balance">✕</button></div>'+content+'</div></div>';
 $("#closeModal").onclick=()=>$("#modal").innerHTML="";
 $("#modalBack").onclick=e=>{if(e.target.id==="modalBack")$("#modal").innerHTML=""};
}
function inventoryUnits(){
 const units=[];
 for(const x of state?.inventory||[])for(let i=0;i<Number(x.quantity||0);i++)units.push({...item(x.key),...x,unit:i+1,unitId:x.key+"::"+i});
 return units;
}
function openStakePicker(){
 const inv=inventoryUnits();
 const inventory=inv.length?'<div class="section-title">ВЫБЕРИ ДО 5 ПОДАРКОВ</div><div class="grid">'+inv.map(x=>giftCard(x,selectedUnitIds.includes(x.unitId))).join("")+'</div>':'<div class="empty">Инвентарь пуст</div>';
 modal("СТАВКА",'<button class="action" id="chooseStars">⭐ ИГРАТЬ ЗА ЗВЁЗДЫ</button>'+inventory+'<div class="sub">Выбрано: '+selectedSources.length+' / 5 · '+money(sourceValue())+' ⭐</div><button class="action" id="confirmSources" '+(!selectedSources.length?'disabled':'')+'>ПОДТВЕРДИТЬ</button>');
 $("#chooseStars").onclick=()=>{sourceMode="stars";selectedSource="";selectedSources=[];selectedUnitIds=[];$("#modal").innerHTML="";render()};
 $$("#modal .gift").forEach(btn=>btn.onclick=()=>{const id=btn.dataset.unitId;if(selectedUnitIds.includes(id))selectedUnitIds=selectedUnitIds.filter(x=>x!==id);else if(selectedUnitIds.length<5)selectedUnitIds.push(id);else toast("Максимум 5 подарков");selectedSources=selectedUnitIds.map(unitId=>inv.find(x=>x.unitId===unitId)?.key).filter(Boolean);openStakePicker()});
 $("#confirmSources").onclick=()=>{sourceMode="gift";selectedSource=selectedSources[0]||"";$("#modal").innerHTML="";render()};
}
function targetAllowed(x,base,source){
 const value=targetValue(x);if(value<base*1.2)return false;
 if(isNft(x)&&chanceForValue(base,value)<.01)return false;
 if(sourceMode==="gift"&&source&&isNft(source)&&isNft(x))return value>=base+100;
 return true;
}
function chanceForValue(base,value){return base>0&&value>base?Math.min(.95,.96*base/value):0}
function chooseCustomMultiplier(){
 const input=$("#customMultiplier"),mult=Number(input?.value);
 if(!Number.isFinite(mult)||mult<1.2){toast("Минимальный множитель — ×1,2");return}
 const base=sourceValue(),source=sourceMode==="gift"?item(selectedSource):null;
 const pool=(sourceMode==="stars"?catalog.concat(starsTargets()):catalog).filter(x=>targetAllowed(x,base,source));
 let target=pool.sort((a,b)=>Math.abs(targetValue(a)/base-mult)-Math.abs(targetValue(b)/base-mult))[0];
 if(sourceMode==="stars"&&mult>=1.2&&mult<=1000){const value=Math.ceil(base*mult);target={key:"stars_"+mult.toFixed(2),name:"Звёзды ×"+mult.toFixed(2),emoji:"⭐",valueStars:value,type:"stars",targetMultiplier:mult}}
 if(!target){toast("Нет доступной цели для такого множителя");return}
 selectedTarget=target.key;render();
}
function openCatalog(){
 const source=sourceMode==="gift"?item(selectedSource):null,base=sourceValue();
 const all=sourceMode==="stars"?catalog.concat(starsTargets()):catalog;
 const allowed=all.filter(x=>targetAllowed(x,base,source)).sort((a,b)=>targetValue(a)-targetValue(b));
 targetKind="all";targetMultiplier="all";
 let targetLimit=36;
 const kinds=sourceMode==="stars"?[["all","Все"],["regular","Подарки"],["nft","NFT"],["stars","Звёзды"]]:[["all","Все"],["regular","Подарки"],["nft","NFT"]];
 const kindMarkup='<div class="filter-row target-kinds">'+kinds.map(([key,label],i)=>'<button class="filter '+(i===0?'active':'')+'" data-kind="'+key+'">'+label+'</button>').join("")+'</div>';
 const multMarkup='<div class="filter-row target-multipliers"><button class="filter active" data-mult="all">Любой x</button><button class="filter" data-mult="1.5">x1.5</button><button class="filter" data-mult="2">x2</button><button class="filter" data-mult="3">x3</button></div>';
 const renderTargets=list=>{
  if(!list.length)return '<div class="empty">'+(catalogRefreshing?'Каталог NFT обновляется…':'Нет подходящих целей с таким множителем')+'</div>';
  const visible=list.slice(0,targetLimit);
  const more=list.length>targetLimit?'<button type="button" class="action market-load-more" id="targetLoadMore">Показать ещё · '+Math.min(36,list.length-targetLimit)+' из '+(list.length-targetLimit)+'</button>':'';
  return '<div class="grid" id="catalogGrid">'+visible.map(x=>giftCard(x,false,base)).join("")+'</div>'+more;
 };
 modal("ВЫБОР ЦЕЛИ",kindMarkup+multMarkup+'<input class="field" id="searchGift" placeholder="Поиск подарка или NFT"><div id="targetResults">'+renderTargets(allowed)+'</div>');
 const bindTargets=()=>{
  $$("#catalogGrid .gift").forEach(btn=>btn.onclick=()=>{const chosen=item(btn.dataset.key);if(chosen&&isNft(chosen))warmImage(chosen);selectedTarget=btn.dataset.key;$("#modal").innerHTML="";render()});
  const more=$("#targetLoadMore");if(more)more.onclick=()=>{targetLimit+=36;show(false)};
 };
 const show=(reset=true)=>{
  if(reset)targetLimit=36;
  let list=allowed.filter(x=>targetKind==="all"||(targetKind==="nft"?isNft(x):targetKind==="regular"?(!isNft(x)&&x.type!=="stars"):x.type===targetKind));
  if(targetMultiplier!=="all"){const m=Number(targetMultiplier);list=list.filter(x=>{const ratio=targetValue(x)/base;return ratio>=m*.90&&ratio<=m*1.10})}
  const q=($("#searchGift")?.value||"").trim().toLowerCase();list=list.filter(x=>String(x.name||"").toLowerCase().includes(q));
  $("#targetResults").innerHTML=renderTargets(list);bindTargets();
 };
 $$(".target-kinds .filter").forEach(btn=>btn.onclick=()=>{targetKind=btn.dataset.kind;$(".target-kinds .active")?.classList.remove("active");btn.classList.add("active");show()});
 $$(".target-multipliers .filter").forEach(btn=>btn.onclick=()=>{targetMultiplier=btn.dataset.mult;$(".target-multipliers .active")?.classList.remove("active");btn.classList.add("active");show()});
 $("#searchGift").oninput=()=>show();bindTargets();
}
async function spinPointer(serverAngle){
 const rotor=$("#roulettePointer");if(!rotor)return;
 const targetAngle=Number.isFinite(Number(serverAngle))?((Number(serverAngle)%360)+360)%360:180;
 rotor.getAnimations().forEach(animation=>animation.cancel());
 rotor.style.transition="none";
 rotor.style.transform="rotate(0deg)";
 void rotor.offsetWidth;
 const stop=1800+targetAngle;
 const anim=rotor.animate(
  [{transform:"rotate(0deg)"},{transform:"rotate("+stop+"deg)"}],
  {duration:fastSpin?1250:5600,easing:fastSpin?"cubic-bezier(.08,.82,.16,1)":"cubic-bezier(.12,.72,.16,1)",fill:"forwards"}
 );
 await anim.finished;
 rotor.style.transform="rotate("+targetAngle+"deg)";
 anim.cancel();
}
async function doUpgrade(){
 if(busy||!canPlay())return;
 busy=true;const button=$("#doUpgrade");if(button)button.disabled=true;
 try{
  const starTarget=sourceMode==="stars"&&selectedTarget.startsWith("stars_");
  const payload=sourceMode==="stars"?(starTarget?{target:"stars",targetMultiplier:Number(selectedTarget.slice(6)),stakeStars:stake}:{target:selectedTarget,stakeStars:stake}):{source:selectedSource,sourceKeys:selectedSources.length?selectedSources:[selectedSource],target:selectedTarget,stakeStars:0};
  const previousMode=sourceMode,previousSource=selectedSource,previousStake=stake;
  const d=await api("/api/upgrader/upgrade",payload);
  await spinPointer(d.wheelAngle);
  await refresh();
  if(d.won&&!starTarget&&d.target){
   selectedTarget="";
   sourceMode="";selectedSource="";selectedSources=[];
   const prize=item(d.target);
   if(prize)showWinModal(prize,d.chance);
   else toast(d.result||"Поздравляем с выигрышем!");
  }else{
   sourceMode=previousMode;selectedSource=previousSource;stake=previousStake;
   if(previousMode==="gift"){const available=Object.fromEntries((state.inventory||[]).map(x=>[x.key,Number(x.quantity||0)]));const kept=[];for(const k of selectedSources){if((available[k]||0)>0){kept.push(k);available[k]--}}selectedSources=kept;selectedUnitIds=[];selectedSource=selectedSources[0]||"";if(!selectedSources.length){sourceMode="";selectedSource=""}}
   if(d.won)selectedTarget="";
   toast(d.won?(d.result||"Апгрейд успешен."):(d.result||"Не повезло"));
  }
 }catch(e){toast(e.message)}
 finally{busy=false;fastSpin=false;render()}
}
function showWinModal(prize,chance){
 const pct=chanceLabel(Number(chance||0));
 modal("ПОЗДРАВЛЯЕМ!",'<div class="win-result"><div class="win-confetti">✦ ✧ ✦</div><div class="win-art">'+art(prize,true)+'</div><div class="win-caption">ТЫ ВЫИГРАЛ</div><h2>'+esc(prize.name||"Подарок")+'</h2><div class="win-chance">Шанс выпадения: <b>'+pct+'</b></div><div class="win-actions"><button class="win-sell" id="winSell">ПРОДАТЬ</button><button class="win-keep" id="winKeep">ОСТАВИТЬ</button><button class="win-upgrade" id="winUpgrade">УЛУЧШИТЬ</button></div></div>');
 $("#winKeep").onclick=()=>{$("#modal").innerHTML="";toast("Подарок сохранён в инвентаре")};
 $("#winSell").onclick=async()=>{
  const btn=$("#winSell");if(btn)btn.disabled=true;
  try{const sold=await api("/api/upgrader/inventory/sell",{key:prize.key});$("#modal").innerHTML="";toast("Подарок продан за "+money(sold.amount)+" ⭐");await refresh()}
  catch(e){if(btn)btn.disabled=false;toast(e.message)}
 };
 $("#winUpgrade").onclick=()=>{
  $("#modal").innerHTML="";sourceMode="gift";selectedSource=prize.key;selectedSources=[prize.key];selectedTarget="";page="upgrade";render();
 };
}
function inventoryPage(){
 const units=inventoryUnits(),nfts=units.filter(isNft),sellable=units.filter(x=>!isNft(x));
 const cards=units.map(x=>'<div class="inventory-item"><div class="inventory-art">'+art(x)+'</div><div class="inventory-info"><b>'+esc(x.name||x.key)+'</b><small>'+money(x.valueStars||x.value)+' ⭐</small></div><div class="inventory-actions">'+(isNft(x)?'<button class="small-action" data-claim="'+esc(x.key)+'">Выдать</button>':'')+'<button class="small-action" data-sell="'+esc(x.key)+'">Продать</button><button class="small-action" data-play="'+esc(x.key)+'">Апгрейд</button></div></div>').join("");
 $("#view").innerHTML=heading("ИНВЕНТАРЬ")+'<section class="panel inventory-summary"><b>'+units.length+' предметов</b><span>'+nfts.length+' NFT · '+sellable.length+' подарков</span></section>'+ (cards||'<div class="empty">Пока пусто</div>');
 $$("[data-sell]").forEach(btn=>btn.onclick=async()=>{try{const d=await api("/api/upgrader/inventory/sell",{key:btn.dataset.sell});toast("Продано за "+money(d.amount)+" ⭐");await refresh()}catch(e){toast(e.message)}});
 $$("[data-play]").forEach(btn=>btn.onclick=()=>{sourceMode="gift";selectedSource=btn.dataset.play;selectedSources=[btn.dataset.play];selectedTarget="";page="upgrade";render()});
 $$("[data-claim]").forEach(btn=>btn.onclick=async()=>{try{const d=await api("/api/upgrader/claim",{key:btn.dataset.claim});toast(d.message||"Заявка отправлена");await refresh()}catch(e){toast(e.message)}});
}
function marketPage(){
 const regular=catalog.filter(x=>x.type==="regular"),nfts=catalog.filter(isNft).sort((a,b)=>{const av=Number(a.valueStars)||0,bv=Number(b.valueStars)||0;if(av===0&&bv===0)return 0;if(av===0)return 1;if(bv===0)return -1;return av-bv});
 const regularCards=regular.map(x=>giftCard(x,false)).join("");
 let query="",limit=36;
 $("#view").innerHTML=heading("МАРКЕТ")+'<div class="market-stats"><span>Подарки <b>'+regular.length+'</b></span><span>NFT-модели <b>'+(catalogRefreshing&&!nfts.length?"…":nfts.length)+'</b></span></div><div class="market-updated">Рыночные цены Telegram Stars · проверено: '+(catalogUpdatedAt?new Date(catalogUpdatedAt).toLocaleString("ru-RU"):"обновляются автоматически")+' · источник StarPrice</div><input class="field" id="marketSearch" placeholder="Найти подарок или NFT"><div class="section-title">ОБЫЧНЫЕ ПОДАРКИ</div><div class="grid" id="marketRegular">'+regularCards+'</div><div class="section-title">NFT · МИНИМАЛЬНЫЕ ЦЕНЫ</div><div class="market-grid" id="marketNfts"></div><button type="button" class="action market-load-more" id="marketLoadMore" hidden>Показать ещё</button>';
 $$("#marketRegular .gift").forEach(btn=>btn.onclick=()=>openMarketBuy(btn.dataset.key));
 const renderNfts=()=>{
  const filtered=query?nfts.filter(x=>String(x.name||"").toLowerCase().includes(query)):nfts;
  const shown=filtered.slice(0,limit);
  $("#marketNfts").innerHTML=shown.map(x=>'<div class="market-card" data-market-name="'+esc(x.name)+'">'+art(x,true)+'<b>'+esc(x.name)+'</b><small>'+(Number(x.valueStars)>0?'Минимум на Telegram: '+money(x.valueStars)+' ⭐':'Нет предложений за ⭐')+'</small></div>').join("")||'<div class="empty">'+(catalogRefreshing?'Обновляем рыночный каталог…':'Нет подходящих NFT')+'</div>';
  const more=$("#marketLoadMore");
  more.hidden=filtered.length<=limit;
  more.textContent="Показать ещё · "+Math.min(36,filtered.length-limit)+" из "+(filtered.length-limit);
 };
 $("#marketSearch").oninput=()=>{query=$("#marketSearch").value.trim().toLowerCase();limit=36;$$('#marketRegular .gift').forEach(btn=>btn.hidden=!btn.textContent.toLowerCase().includes(query));renderNfts()};
 $("#marketLoadMore").onclick=()=>{limit+=36;renderNfts()};
 renderNfts();
}
function openMarketBuy(key){
 const g=catalog.find(x=>x.key===key);
 if(!g||g.type!=="regular"){toast("Этот подарок нельзя купить");return}
 let quantity=1;
 const draw=()=>{
  const total=Number(g.valueStars)*quantity,balance=Number(state?.starBalance||0),enough=balance>=total;
  modal("ПОКУПКА ПОДАРКА",'<div class="market-buy-item">'+art(g,true)+'<b>'+esc(g.name)+'</b><small>'+money(g.valueStars)+' ⭐ за штуку</small></div><div class="quantity-picker"><button type="button" class="small-action" id="qtyMinus" '+(quantity<=1?'disabled':'')+'>−</button><b id="buyQuantity">'+quantity+'</b><button type="button" class="small-action" id="qtyPlus" '+(quantity>=100?'disabled':'')+'>+</button></div><div class="section-title">ИТОГО: '+money(total)+' ⭐</div><div class="sub">Твой баланс: '+money(balance)+' ⭐</div>'+(enough?'':'<div class="error-note">Не хватает '+money(total-balance)+' ⭐. Пополни баланс в профиле.</div>')+'<button type="button" class="action" id="buyConfirm" '+(enough?'':'disabled')+'>КУПИТЬ '+quantity+'</button>');
  $("#qtyMinus").onclick=()=>{quantity=Math.max(1,quantity-1);draw()};
  $("#qtyPlus").onclick=()=>{quantity=Math.min(100,quantity+1);draw()};
  $("#buyConfirm").onclick=async()=>{
   const btn=$("#buyConfirm");btn.disabled=true;
   try{const result=await api("/api/upgrader/market/buy",{key:key,quantity:quantity});$("#modal").innerHTML="";toast("Куплено: "+quantity+" × "+g.name+" · −"+money(result.price)+" ⭐");await refresh()}
   catch(e){toast(e.message);btn.disabled=false}
  };
 };
 draw();
}
function casePage(){
 const availableAt=Number(state?.freeCaseAvailableAt||0),now=Math.floor(Date.now()/1000),remaining=Math.max(0,availableAt-now);
 const ready=remaining<=0&&!caseOpening;
 const totalMinutes=Math.ceil(remaining/60),clock=remaining>0?Math.floor(totalMinutes/60)+"ч "+(totalMinutes%60)+"м":"ГОТОВ К ОТКРЫТИЮ";
 $("#view").innerHTML=heading("БЕСПЛАТНЫЙ КЕЙС · 24 ЧАСА")
 +'<section class="panel free-case-panel"><div class="free-case-glow"></div><div class="free-case-icon" aria-hidden="true"><svg viewBox="0 0 160 140" role="img"><defs><linearGradient id="crateBody" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#f04b5c"/><stop offset="1" stop-color="#64111f"/></linearGradient><linearGradient id="crateGold" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#ffe9a7"/><stop offset="1" stop-color="#b7792d"/></linearGradient></defs><path d="M22 48 34 23h92l12 25-12 17H34z" fill="#351018" stroke="url(#crateGold)" stroke-width="5"/><path d="M27 50h106l-8 17H35z" fill="#8f1c30" stroke="#f7c66c" stroke-width="3"/><rect x="25" y="61" width="110" height="62" rx="12" fill="url(#crateBody)" stroke="url(#crateGold)" stroke-width="5"/><path d="M39 66v50m82-50v50M25 83h110" stroke="#f4c66e" stroke-width="5" opacity=".85"/><rect x="67" y="70" width="26" height="37" rx="7" fill="#210b11" stroke="#ffe2a0" stroke-width="4"/><path d="m80 77 9 10-9 10-9-10z" fill="#f7c86d"/><circle cx="80" cy="87" r="4" fill="#fff1c7"/></svg></div><div class="free-case-kicker">DAILY DROP</div><h2>БЕСПЛАТНЫЙ КЕЙС</h2><p>Один бесплатный кейс каждые 24 часа. Внутри звёзды, подарки Telegram и редкий NFT.</p><div class="case-reward-tags"><span>⭐ 1–20 звёзд</span><span>🎁 Telegram Gifts</span><span>💎 NFT</span></div><div class="case-cooldown" id="caseCooldown">'+clock+'</div><button type="button" class="action case-open" id="openFreeCase" '+(ready?"":"disabled")+'>'+(caseOpening?"ПРОКРУТКА…":ready?"ОТКРЫТЬ КЕЙС":"СЛЕДУЮЩИЙ КЕЙС ПОЗЖЕ")+'</button><small class="case-note">Шанс звёзд выше, подарков ниже, NFT — очень редкий.</small></section>';
 const button=$("#openFreeCase");if(button)button.onclick=openFreeCase;
}
async function openFreeCase(){
 if(caseOpening)return;
 caseOpening=true;render();
 try{
  const result=await api("/api/upgrader/case/open",{});
  const prize=result.prize||{};
  const teaser=(Array.isArray(result.teaser)&&result.teaser.length?result.teaser:randomCatalogTeaser(25)).concat([{type:"stars",name:"1 ⭐",amount:1},{type:"stars",name:"3 ⭐",amount:3},{type:"stars",name:"5 ⭐",amount:5},{type:"stars",name:"10 ⭐",amount:10}]);
  const shuffled=teaser.slice(0,100).sort(()=>Math.random()-.5);
  const tiles=Array.from({length:25},(_,i)=>i===20?prize:shuffled.length?shuffled[i%shuffled.length]:{type:"stars",name:"Звёзды",emoji:"⭐",value:2});
  const reel='<div class="case-reel-window"><div class="case-reel-track" id="caseReelTrack">'+tiles.map(x=>'<div class="case-reel-tile">'+(x.type==="stars"?'<span class="case-star">⭐</span>':x.image?'<img src="'+esc(x.image)+'" alt="">':'<span class="case-gift">🎁</span>')+'<b>'+esc(x.name||"Подарок")+'</b><small>'+(x.type==="stars"?money(x.amount||x.value||0)+" ⭐":"Подарок")+'</small></div>').join("")+'</div><i class="case-reel-marker"></i></div>';
  modal("ОТКРЫТИЕ КЕЙСА",reel+'<div class="case-reveal-status">Кейс открывается…</div>');
  const track=$("#caseReelTrack");if(track){track.style.transition="none";track.style.transform="translateX(0)";void track.offsetWidth;track.style.transition="transform 3.6s cubic-bezier(.08,.72,.12,1)";track.style.transform="translateX(calc(-2640px + 50% - 66px))"}
  await new Promise(resolve=>setTimeout(resolve,3800));
  const content=prize.type==="stars"?'<div class="case-result-icon">⭐</div>':prize.image?'<img class="case-result-image" src="'+esc(prize.image)+'" alt="">':'<div class="case-result-icon">🎁</div>';
  $("#modal").innerHTML='<div class="modal-back"><div class="modal-sheet case-result-sheet"><div class="modal-head"><b>ТВОЯ НАГРАДА</b><button id="closeCaseResult" class="balance">✕</button></div>'+content+'<h2>'+esc(prize.name||"Награда")+'</h2><p>'+(prize.type==="stars"?"Начислено "+money(prize.amount)+" ⭐":"Подарок добавлен в инвентарь")+'</p><button class="action" id="caseDone">ЗАБРАТЬ</button></div></div>';
  $("#closeCaseResult").onclick=$("#caseDone").onclick=async()=>{$("#modal").innerHTML="";caseOpening=false;await refresh();page="case";render()};
  await refresh();
 }catch(e){caseOpening=false;toast(e.message);await refresh();page="case";render()}
}
async function startTopup(amount){
 if(!Number.isInteger(amount)||amount<10||amount>10000){toast("Введи сумму от 10 до 10 000 ⭐.");return}
 if(!tg||typeof tg.openInvoice!=="function"){toast("Открой мини-приложение внутри Telegram, чтобы оплатить Stars.");return}
 try{
  const invoice=await api("/api/upgrader/topup/invoice",{amount});
  tg.openInvoice(invoice.invoiceUrl,async status=>{
   if(status==="paid"){toast("Оплата прошла. Баланс обновляется…");await refresh()}
   else if(status==="failed"){toast("Telegram не смог завершить оплату. Попробуй ещё раз.")}
  });
 }catch(e){toast(e.message)}
}
function moderatorCasePage(){
 if(!state?.isModerator){page="case";render();return}
 const availableAt=Number(state?.moderatorCaseAvailableAt||0),now=Math.floor(Date.now()/1000),remaining=Math.max(0,availableAt-now);
 const totalMinutes=Math.ceil(remaining/60),clock=remaining>0?Math.floor(totalMinutes/60)+"ч "+(totalMinutes%60)+"м":"ГОТОВ К ОТКРЫТИЮ";
 const ready=remaining<=0&&!caseOpening;
 $("#view").innerHTML=heading("КЕЙС МОДЕРАЦИИ · 24 ЧАСА")
 +'<section class="panel free-case-panel moderator-case-panel"><div class="free-case-glow"></div><div class="free-case-icon" aria-hidden="true"><svg viewBox="0 0 160 140"><defs><linearGradient id="modCrate" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#ff5968"/><stop offset="1" stop-color="#420914"/></linearGradient><linearGradient id="modGold" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#fff0b4"/><stop offset="1" stop-color="#d28b36"/></linearGradient></defs><path d="M22 48 34 23h92l12 25-12 17H34z" fill="#2b0b12" stroke="url(#modGold)" stroke-width="5"/><path d="M27 50h106l-8 17H35z" fill="#a61e37" stroke="#ffdc8a" stroke-width="3"/><rect x="25" y="61" width="110" height="62" rx="12" fill="url(#modCrate)" stroke="url(#modGold)" stroke-width="5"/><path d="M39 66v50m82-50v50M25 83h110" stroke="#ffd47a" stroke-width="5"/><rect x="67" y="70" width="26" height="37" rx="7" fill="#24070d" stroke="#ffe2a0" stroke-width="4"/><path d="m80 77 9 10-9 10-9-10z" fill="#ffdb78"/></svg></div><div class="free-case-kicker">MODERATOR DROP</div><h2>КЕЙС МОДЕРАЦИИ</h2><p>Отдельный кейс для модераторов и администрации. Один раз каждые 24 часа. Призы дороже обычного кейса.</p><div class="case-reward-tags"><span>⭐ 5–24 звезды</span><span>🎁 Telegram Gifts</span><span>💎 Редкий NFT</span></div><div class="case-cooldown">'+clock+'</div><button type="button" class="action case-open" id="openModeratorCase" '+(ready?"":"disabled")+'>'+(caseOpening?"ПРОКРУТКА…":ready?"ОТКРЫТЬ КЕЙС":"СЛЕДУЮЩИЙ КЕЙС ПОЗЖЕ")+'</button><small class="case-note">Доступ только модераторам и администраторам. Лимит обновляется через 24 часа.</small></section>';
 const button=$("#openModeratorCase");if(button)button.onclick=openModeratorCase;
}
async function openModeratorCase(){
 if(caseOpening||!state?.isModerator)return;
 caseOpening=true;render();
 try{
  const result=await api("/api/upgrader/mod-case/open",{});
  const prize=result.prize||{};
  const teaser=randomCatalogTeaser(25).concat([5,6,7,8,9,14,19,24].map(n=>({type:"stars",name:n+" ⭐",amount:n,value:n})));
  const shuffled=teaser.slice().sort(()=>Math.random()-.5);
  const tiles=Array.from({length:25},(_,i)=>i===20?prize:shuffled.length?shuffled[i%shuffled.length]:{type:"stars",name:"Звёзды",emoji:"⭐",value:5});
  const reel='<div class="case-reel-window"><div class="case-reel-track" id="caseReelTrack">'+tiles.map(x=>'<div class="case-reel-tile">'+(x.type==="stars"?'<span class="case-star">⭐</span>':x.image?'<img src="'+esc(x.image)+'" alt="">':'<span class="case-gift">🎁</span>')+'<b>'+esc(x.name||"Подарок")+'</b><small>'+(x.type==="stars"?money(x.amount||x.value||0)+" ⭐":"Подарок")+'</small></div>').join("")+'</div><i class="case-reel-marker"></i></div>';
  modal("КЕЙС МОДЕРАЦИИ",reel+'<div class="case-reveal-status">Кейс открывается…</div>');
  const track=$("#caseReelTrack");if(track){track.style.transition="none";track.style.transform="translateX(0)";void track.offsetWidth;track.style.transition="transform 3.6s cubic-bezier(.08,.72,.12,1)";track.style.transform="translateX(calc(-2640px + 50% - 66px))"}
  await new Promise(resolve=>setTimeout(resolve,3800));
  const content=prize.type==="stars"?'<div class="case-result-icon">⭐</div>':prize.image?'<img class="case-result-image" src="'+esc(prize.image)+'" alt="">':'<div class="case-result-icon">🎁</div>';
  $("#modal").innerHTML='<div class="modal-back"><div class="modal-sheet case-result-sheet"><div class="modal-head"><b>ТВОЯ НАГРАДА</b><button id="closeCaseResult" class="balance">✕</button></div>'+content+'<h2>'+esc(prize.name||"Награда")+'</h2><p>'+(prize.type==="stars"?"Начислено "+money(prize.amount)+" ⭐":"Подарок добавлен в инвентарь")+'</p><button class="action" id="caseDone">ЗАБРАТЬ</button></div></div>';
  $("#closeCaseResult").onclick=$("#caseDone").onclick=async()=>{$("#modal").innerHTML="";caseOpening=false;await refresh();page="moderatorCase";render()};
  await refresh();
 }catch(e){caseOpening=false;toast(e.message);await refresh();page="moderatorCase";render()}
}
function withdrawalStatus(status){
 return ({pending:"ОЖИДАЕТ ПРОВЕРКИ",processing:"В ОБРАБОТКЕ",completed:"ВЫПОЛНЕНО",cancelled:"ОТМЕНЕНО",rejected:"ОТКЛОНЕНО"})[status]||status;
}
async function loadWithdrawalAdmin(){
 if(!state?.isUpgraderAdmin)return;
 const host=$("#withdrawAdminList");if(!host)return;
 try{
  const d=await api("/api/upgrader/admin/state");
  const rows=d.withdrawals||[],candidates=d.nftCandidates||[];
  if(!rows.length){host.innerHTML='<div class="empty">Новых заявок на вывод нет.</div>';return}
  host.innerHTML=rows.map(w=>{
   const options=candidates.filter(x=>Number(x.valueStars)<=Number(w.amount)).sort((a,b)=>b.valueStars-a.valueStars);
   return '<div class="withdraw-admin-card"><b>Заявка #'+w.id+' · '+money(w.amount)+' ⭐</b><small>Пользователь: '+w.userId+' · комиссия оплачена: '+w.fee+' ⭐</small><select class="field" id="withdrawGift'+w.id+'"><option value="">Выбрать NFT не дороже суммы</option>'+options.map(x=>'<option value="'+esc(x.key)+'">'+esc(x.name)+' · '+money(x.valueStars)+' ⭐</option>').join("")+'</select><div class="withdraw-admin-actions"><button class="small-action" data-withdraw-complete="'+w.id+'">ОТМЕТИТЬ ВЫДАННЫМ</button><button class="small-action" data-withdraw-reject="'+w.id+'">ОТКЛОНИТЬ И ВЕРНУТЬ</button></div></div>';
  }).join("");
  $$("[data-withdraw-complete]").forEach(btn=>btn.onclick=async()=>{
   const id=Number(btn.dataset.withdrawComplete),giftKey=$("#withdrawGift"+id)?.value;
   if(!giftKey){toast("Сначала выбери NFT для этой заявки.");return}
   btn.disabled=true;
   try{await api("/api/upgrader/admin/action",{action:"withdraw_complete",id,giftKey});toast("Заявка отмечена выполненной. Не забудь передать NFT пользователю.");await loadWithdrawalAdmin();await refresh()}
   catch(e){toast(e.message);btn.disabled=false}
  });
  $$("[data-withdraw-reject]").forEach(btn=>btn.onclick=async()=>{
   btn.disabled=true;
   try{const d=await api("/api/upgrader/admin/action",{action:"withdraw_reject",id:Number(btn.dataset.withdrawReject)});toast("Заявка отклонена. Возвращено "+money(d.refunded)+" ⭐.");await loadWithdrawalAdmin();await refresh()}
   catch(e){toast(e.message);btn.disabled=false}
  });
 }catch(e){host.innerHTML='<div class="empty">'+esc(e.message)+'</div>'}
}
function profilePage(){
 const st=state?.stats||{},withdrawals=state?.withdrawals||[];
 const statuses=withdrawals.map(w=>'<div class="withdraw-row"><div><b>Заявка #'+w.id+' · '+money(w.amount)+' ⭐</b><small>Комиссия '+w.fee+' ⭐ · '+withdrawalStatus(w.status)+(w.giftName?' · '+esc(w.giftName):'')+'</small></div>'+(w.status==="pending"?'<button class="small-action" data-withdraw-cancel="'+w.id+'">ОТМЕНИТЬ</button>':'')+'</div>').join("");
 const stats='<div class="profile-stats"><div class="profile-stat"><small>ПОТРАЧЕНО</small><b>'+money(st.turnover)+' ⭐</b></div><div class="profile-stat"><small>ПОБЕДЫ</small><b>'+money(st.wins)+'</b></div><div class="profile-stat"><small>ШАНС ПОБЕДЫ</small><b>'+Number(st.winRate||0).toLocaleString("ru-RU")+'%</b></div><div class="profile-stat"><small>ВСЕГО РАУНДОВ</small><b>'+money(st.rounds)+'</b></div><div class="profile-stat"><small>САМЫЙ ДОРОГОЙ ВЫИГРЫШ</small><b>'+money(st.biggestWin)+' ⭐</b></div><div class="profile-stat"><small>ЛЮБИМЫЙ РЕЖИМ</small><b>'+esc(st.favoriteGame||"Пока нет данных")+'</b></div></div>';
 const history=(state?.history||[]).map(x=>'<div class="row"><div><b>'+esc(x.source)+' → '+esc(x.target)+'</b><small>'+esc(x.date||"")+'</small></div><b class="'+(x.won?"win":"loss")+'">'+(x.won?"ПОБЕДА":"ПРОИГРЫШ")+'</b></div>').join("");
 $("#view").innerHTML=heading("ПРОФИЛЬ")
 +'<section class="panel profile-hero"><div class="profile-identity"><div class="profile-avatar">'+(tgUser.photo_url?'<img src="'+esc(tgUser.photo_url)+'" alt="">':'<span>'+esc((tgUser.first_name||"И").charAt(0))+'</span>')+'</div><div><b>'+esc(tgUser.first_name||state?.user?.name||"Игрок")+'</b><small>@'+esc(tgUser.username||"telegram")+'</small></div></div><div class="profile-balance"><small>ТВОЙ БАЛАНС</small><h1 class="gold">'+money(state?.starBalance)+' ⭐</h1></div></section>'
 +stats
 +'<section class="panel topup-panel" id="topupPanel"><b>ПОПОЛНЕНИЕ БАЛАНСА</b><p class="sub">Оплата через Telegram Stars. Минимум 10 ⭐ · 1 оплаченная ⭐ = 1 ⭐ на балансе.</p><input class="field" id="topupAmount" type="number" inputmode="numeric" min="10" max="10000" step="1" value="10" placeholder="Сумма от 10 до 10 000 ⭐"><div class="topup-grid">'+[50,100,250,500,1000].map(n=>'<button type="button" class="topup-option" data-topup="'+n+'">⭐ '+n+'</button>').join("")+'</div><button type="button" class="action" id="topupCustom">ПОПОЛНИТЬ НА УКАЗАННУЮ СУММУ</button></section>'
 +'<section class="panel withdrawal-panel" id="withdrawPanel"><b>ВЫВОД NFT</b><p class="sub">Укажи сумму в звёздах. Мы подберём NFT подходящей стоимости. Комиссия за передачу — 25 ⭐. При отмене вернём всю сумму вместе с комиссией.</p><input class="field" id="withdrawAmount" type="number" min="1" step="1" inputmode="numeric" placeholder="Сумма вывода в ⭐"><small class="withdraw-fee">С баланса спишется сумма вывода + 25 ⭐</small><button class="action" id="withdrawCreate">СОЗДАТЬ ЗАЯВКУ</button><div class="section-title">МОИ ЗАЯВКИ</div>'+(statuses||'<div class="empty">Заявок пока нет.</div>')+'</section>'
 +'<section class="panel"><b>ПРОМОКОД</b><input class="field" id="promoCode" placeholder="Промокод"><button class="action" id="redeemPromo">АКТИВИРОВАТЬ</button></section>'
 +(state?.isUpgraderAdmin?'<section class="panel withdrawal-admin-panel"><b>АДМИН-ПАНЕЛЬ · ВЫВОДЫ</b><p class="sub">Проверяй заявки, выбирай подходящий NFT и отмечай фактическую передачу.</p><div id="withdrawAdminList"><div class="loading">Загрузка заявок…</div></div></section>':'')
 +'<div class="section-title">ИСТОРИЯ ИГР</div><section class="panel">'+(history||'<div class="empty">История пуста</div>')+'</section>';
 $$(".topup-option").forEach(button=>button.onclick=()=>{$("#topupAmount").value=button.dataset.topup;});
 $("#topupCustom").onclick=()=>startTopup(Number($("#topupAmount").value));
 $("#redeemPromo").onclick=async()=>{try{const d=await api("/api/upgrader/promo/redeem",{code:$("#promoCode").value});toast(d.type==="nft"?"🎉 Выпал NFT: "+d.giftName:"Начислено "+money(d.amount)+" ⭐");await refresh()}catch(e){toast(e.message)}};
 $("#withdrawCreate").onclick=async()=>{
  const amount=Number($("#withdrawAmount").value),btn=$("#withdrawCreate");
  if(!Number.isInteger(amount)||amount<1){toast("Укажи целую сумму для вывода.");return}
  btn.disabled=true;
  try{const d=await api("/api/upgrader/withdraw/create",{amount});toast("Заявка #"+d.id+" создана. Списано "+money(amount+25)+" ⭐.");await refresh()}
  catch(e){toast(e.message);btn.disabled=false}
 };
 $$("[data-withdraw-cancel]").forEach(btn=>btn.onclick=async()=>{
  btn.disabled=true;
  try{const d=await api("/api/upgrader/withdraw/cancel",{id:Number(btn.dataset.withdrawCancel)});toast("Заявка отменена. Возвращено "+money(d.refunded)+" ⭐.");await refresh()}
  catch(e){toast(e.message);btn.disabled=false}
 });
 if(state?.isUpgraderAdmin)loadWithdrawalAdmin();
}
function scheduleCatalogRetry(){
 if(catalogRetryTimer)clearTimeout(catalogRetryTimer);
 catalogRetryTimer=setTimeout(()=>{loadCatalog().then(()=>{if(state)render()}).catch(error=>console.warn("Catalog retry:",error))},15000);
}
async function loadCatalog(){
 try{
  const d=await api("/api/upgrader/catalog");
  catalogUpdatedAt=d.updatedAt||d.nftUpdatedAt||d.telegramUpdatedAt||"";
  catalogRefreshing=Boolean(d.refreshing);
  catalog=(d.gifts||[]).filter(x=>x.key);
  if(catalogRefreshing)scheduleCatalogRetry();
  else if(catalogRetryTimer){clearTimeout(catalogRetryTimer);catalogRetryTimer=null}
  if(!catalog.length&&!catalogRefreshing)throw Error("Каталог пока недоступен.");
  // NFT images load on demand; the full catalogue never blocks app startup.
 }catch(error){scheduleCatalogRetry();throw error}
}
async function refresh(){state=await api("/api/upgrader/state");render()}
async function init(){
 const boot=$("#bootScreen");
 try{
  // Account state is enough to open the interface. Catalog must never hold the boot screen.
  await refresh();
  if(boot){boot.classList.add("boot-ready");setTimeout(()=>boot.remove(),220)}
  loadCatalog().then(()=>{if(state)render()}).catch(error=>{console.warn("Catalog load:",error);toast("Каталог подарков пока не загрузился. Попробуй обновить страницу.")});
  // Refresh market data every fifteen minutes, matching the Telegram marketplace update cadence.
  setInterval(async()=>{try{await loadCatalog();if(page==="market")render()}catch(error){console.warn("Market refresh:",error)}},900000);
 }catch(e){
  if(boot)boot.remove();
  $("#view").innerHTML='<div class="error"><b>Не удалось открыть апгрейдер</b><br>'+esc(e.message)+'</div>';
  console.error(e)
 }
}
$$(".tab").forEach(btn=>btn.onclick=()=>{page=btn.dataset.page;render()});
init();
})();
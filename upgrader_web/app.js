(()=>{"use strict";
const tg=window.Telegram?.WebApp||null;
if(tg){tg.ready();tg.expand()}
const $=s=>document.querySelector(s),$$=s=>[...document.querySelectorAll(s)];
let page="upgrade",state=null,catalog=[],catalogUpdatedAt="",selectedSource="",selectedTarget="",busy=false,stake=1,sourceMode="",targetKind="all",targetMultiplier="all";
const preloadedImages=new Map();
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const money=n=>Number(n||0).toLocaleString("ru-RU");
const headers=()=>({"Content-Type":"application/json","X-Telegram-Init-Data":tg?.initData||""});
async function api(url,body){const r=await fetch(url,{method:body?"POST":"GET",headers:headers(),cache:"no-store",...(body?{body:JSON.stringify(body)}:{})});const d=await r.json().catch(()=>({error:"Ответ сервера не JSON"}));if(!r.ok)throw Error(d.error||("HTTP "+r.status));return d}
function toast(s){const n=document.createElement("div");n.className="toast";n.textContent=s;document.body.append(n);setTimeout(()=>n.remove(),3200)}
const image=x=>x?.image||x?.imageUrl||"";
function warmImage(x){const url=image(x);if(!url)return Promise.resolve(null);if(preloadedImages.has(url))return preloadedImages.get(url);const promise=new Promise(resolve=>{const img=new Image();img.decoding="async";img.onload=async()=>{try{if(img.decode)await img.decode()}catch(_){}resolve(img)};img.onerror=()=>resolve(null);img.src=url;if(img.complete&&img.naturalWidth>0)resolve(img)});preloadedImages.set(url,promise);return promise}
async function preloadNftImages(onProgress=()=>{}){const urls=[...new Set(catalog.filter(isNft).map(image).filter(Boolean))];let index=0,done=0;onProgress(0,urls.length);const worker=async()=>{while(index<urls.length){const url=urls[index++];await warmImage({image:url});done++;onProgress(done,urls.length)}};await Promise.all(Array.from({length:Math.min(6,urls.length)},worker));onProgress(urls.length,urls.length)}
function isNft(x){return String(x?.key||"").startsWith("nft_")||x?.key==="nft"||x?.type==="nft"}
function art(x,showImage=true){
 const fallback=isNft(x)?'<div class="nft-mark">NFT</div>':'<div class="gift-placeholder">'+(x?.emoji||"🎁")+'</div>';
 if(!showImage||!image(x))return fallback;
 const hiddenFallback=fallback.replace('class="nft-mark"','class="nft-mark" hidden').replace('class="gift-placeholder"','class="gift-placeholder" hidden');
 return '<img src="'+esc(image(x))+'" data-fallback="'+esc(x?.imageFallback||"")+'" loading="lazy" decoding="async" alt="" onerror="if(this.dataset.fallback){const f=this.dataset.fallback;this.dataset.fallback=\'\';this.src=f}else{this.style.display=\'none\';this.nextElementSibling.hidden=false}">'+hiddenFallback;
}
function giftCard(x,selected=false,baseValue=0){
 const value=Number(x.valueStars||x.value||0),multiple=baseValue>0&&value>baseValue?"x"+(value/baseValue).toFixed(2):"";
 return '<button class="gift '+(selected?'selected':'')+'" data-key="'+esc(x.key||"")+'">'+art(x,true)+'<b>'+esc(x.name||"Telegram Gift")+'</b><small>'+money(value)+' ⭐</small><em>'+(multiple||(isNft(x)?"NFT":x.type==="stars"?"Звёзды":"Подарок"))+'</em></button>';
}
function heading(t){return '<div class="heading"><h1>'+t+'</h1></div>'}
function starsTargets(){return [1.2,1.5,2,3].map(multiplier=>({key:"stars_"+String(multiplier),name:"Звёзды ×"+String(multiplier),emoji:"⭐",valueStars:Math.ceil(Number(stake)*multiplier),type:"stars",targetMultiplier:multiplier}))}
const item=k=>catalog.find(x=>x.key===k)||starsTargets().find(x=>x.key===k)||(sourceMode==="stars"&&String(k||"").startsWith("stars_")?(()=>{const mult=Number(String(k).slice(6));return Number.isFinite(mult)&&mult>=1.2?{key:k,name:"Звёзды ×"+mult,emoji:"⭐",valueStars:Math.ceil(Number(stake)*mult),type:"stars",targetMultiplier:mult}:null})():null)||state?.gifts?.find(x=>x.key===k)||state?.inventory?.find(x=>x.key===k);
function sourceValue(){return sourceMode==="stars"?Number(stake):sourceMode==="gift"?Number(item(selectedSource)?.valueStars||item(selectedSource)?.value||0):0}
function targetValue(x){return Number(x?.valueStars||x?.value||0)}
function multiplierCandidate(multiplier){const base=sourceValue();if(!base)return null;const source=sourceMode==="gift"?item(selectedSource):null;const pool=(sourceMode==="stars"?catalog.concat(starsTargets()):catalog).filter(x=>targetAllowed(x,base,source));return pool.filter(x=>{const ratio=targetValue(x)/base;return ratio>=multiplier*.90&&ratio<=multiplier*1.10}).sort((a,b)=>Math.abs(targetValue(a)/base-multiplier)-Math.abs(targetValue(b)/base-multiplier))[0]||null}
function chooseMultiplier(multiplier){const target=multiplierCandidate(multiplier);if(!target){toast("Нет подарка с подходящим множителем ×"+multiplier);return}selectedTarget=target.key;render()}
function chanceFor(x){const a=sourceValue(),b=targetValue(x);return a>0&&b>a?Math.min(.95,.96*a/b):0}
function chanceLabel(chance){const pct=chance*100;return pct<0.01?pct.toFixed(4)+"%":pct<1?pct.toFixed(3)+"%":pct.toFixed(1)+"%"}
function render(){
 $("#balance").textContent="⭐ "+money(state?.starBalance||0);
 $$(".tab").forEach(b=>b.classList.toggle("active",b.dataset.page===page));
 if(page==="upgrade")upgradePage();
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
 return !!item(selectedSource)&&(state.inventory||[]).some(x=>x.key===selectedSource&&x.quantity>0);
}
function upgradePage(){
 const source=item(selectedSource),target=item(selectedTarget),balance=Number(state?.starBalance||0);
 const sourceCard=sourceMode==="stars"
  ?'<div class="source-preview"><b>⭐ '+money(stake)+'</b><input class="field" id="stakeAmount" type="number" min="1" max="'+balance+'" step="1" '+(balance<1?'disabled':'')+' value="'+esc(stake)+'" placeholder="Сумма"><input class="stake-range" id="stakeSlider" type="range" min="1" max="'+Math.max(1,balance)+'" step="1" '+(balance<1?'disabled':'')+' value="'+Math.min(Math.max(1,stake),Math.max(1,balance))+'"></div>'
  :sourceMode==="gift"?'<div class="source-preview">'+(source?art(source):'<div class="gift-placeholder">🎁</div>')+'<b>'+(source?esc(source.name):"")+'</b><small>'+(source?money(source.valueStars||source.value)+" ⭐":"")+'</small></div>'
  :'<div class="source-preview"><b>Выбрать ставку</b></div>';
 $("#view").innerHTML=heading("АПГРЕЙД")
 +'<section class="panel"><div class="duel"><div class="pick source-pick" id="sourcePick"><span class="pick-label">ВАША СТАВКА</span>'+sourceCard+'</div><button type="button" class="center-plus" id="centerPlus">＋</button><button class="pick target-pick" id="targetPick"><span class="pick-label">ЖЕЛАЕМАЯ ЦЕЛЬ</span>'+(target?art(target):'<div class="gift-placeholder">＋</div>')+'<strong>'+(target?esc(target.name):"Выбрать подарок")+'</strong><small>'+(target?money(target.valueStars||target.value)+" ⭐":"Каталог подарков") +'</small>'+(target?'<em class="target-ratio">×'+(targetValue(target)/Math.max(1,sourceValue())).toFixed(2)+'</em>':"")+'</button></div>'
 +'<div class="quick-multipliers"><div class="quick-title">БЫСТРЫЙ ВЫБОР МНОЖИТЕЛЯ</div><div class="quick-row">'+[1.2,1.5,2,3].map(m=>'<button class="quick-multiplier '+(target&&Math.abs(targetValue(target)/Math.max(1,sourceValue())-m)<=m*.10?"active":"") +'" data-multiplier="'+m+'" '+(!multiplierCandidate(m)?"disabled":"")+'><b>×'+m+'</b><small>'+(multiplierCandidate(m)?"Подобрать цель":"Нет цели") +'</small></button>').join("")+'</div><div class="custom-multiplier"><input class="field" id="customMultiplier" type="number" min="1.2" max="1000" step="0.01" placeholder="Например, 2.75"><button class="small-action" id="applyCustomMultiplier">ПРИМЕНИТЬ ×</button></div></div>'
 +'<div class="chance-wrap"><div class="roulette-wrap"><div class="chance-dial" id="rouletteWheel" style="--win:'+(chanceFor(target)*360)+'deg;--start:'+(-chanceFor(target)*180)+'deg"><div class="dial-center"><b id="chancePercent">'+(target?chanceLabel(chanceFor(target)):"—")+'</b><small>ШАНС</small></div></div><div class="roulette-pointer" id="roulettePointer" aria-hidden="true"><svg viewBox="0 0 280 280" xmlns="http://www.w3.org/2000/svg"><defs><linearGradient id="curseSkin" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#f6c2a8"/><stop offset=".48" stop-color="#b96b68"/><stop offset="1" stop-color="#4a1725"/></linearGradient><linearGradient id="curseNail" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#27101b"/><stop offset=".5" stop-color="#09070b"/><stop offset="1" stop-color="#8f263b"/></linearGradient><filter id="curseGlow" x="-80%" y="-80%" width="260%" height="260%"><feGaussianBlur stdDeviation="4" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs><path d="M140 145 C126 130 119 111 117 88 L112 42 C111 27 119 15 129 14 C139 13 145 22 146 35 L151 78 L155 38 C156 24 164 17 173 21 C182 25 183 36 181 49 L175 101 C173 120 163 137 151 148Z" fill="url(#curseSkin)" stroke="#f3a29b" stroke-width="2.5" filter="url(#curseGlow)"/><path d="M123 18 C127 7 141 5 147 16 L151 36 L128 41Z" fill="url(#curseNail)" stroke="#ff9c9b" stroke-width="2"/><path d="M132 45 L151 48 M127 65 L154 68 M130 89 L158 91 M135 111 L159 113" stroke="#4a1725" stroke-width="5" stroke-linecap="round"/><path d="M119 77 L159 82 M121 101 L158 106" stroke="#e8a09a" stroke-width="3" stroke-linecap="round"/><path d="M139 130 C123 137 112 149 108 163 C104 179 115 190 130 188 L154 185 C170 182 179 168 169 154 L151 137Z" fill="url(#curseSkin)" stroke="#f3a29b" stroke-width="2"/><path d="M119 150 L163 161 M113 165 L160 176" stroke="#6b1b2d" stroke-width="5" stroke-linecap="round"/><path d="M127 153 L155 162 M121 169 L151 178" stroke="#ff8d8d" stroke-width="2" stroke-linecap="round"/><circle cx="140" cy="140" r="13" fill="#260d17" stroke="#ff6c78" stroke-width="3"/><circle cx="140" cy="140" r="5" fill="#ffd1b2" filter="url(#curseGlow)"/></svg></div></div><div class="chance-legend"><span><i class="green-dot"></i> <b id="chanceWin">'+(target?chanceLabel(chanceFor(target)):"—")+'</b></span><span><i class="gray-dot"></i> <b id="chanceLoss">'+(target?chanceLabel(1-chanceFor(target)):"—")+'</b></span></div></div>'
 +'<button class="action" id="doUpgrade" '+(!target||!chanceFor(target)||!canPlay()||busy?"disabled":"")+'>'+(sourceMode==="stars"?"АПГРЕЙД ЗА ⭐":"АПГРЕЙД")+'</button>'
 +(sourceMode==="stars"&&stake>balance?'<div class="sub error-note">Недостаточно ⭐</div>':"")+'</section>';
 if($("#stakeAmount")){
  const syncStake=value=>{const v=Number(value);stake=Number.isFinite(v)?Math.max(1,Math.min(balance,Math.floor(v))):1;$("#stakeAmount").value=String(stake);if($("#stakeSlider"))$("#stakeSlider").value=String(stake);const label=$(".source-preview b");if(label)label.textContent="⭐ "+money(stake);updateOdds()};
  $("#stakeAmount").onclick=e=>e.stopPropagation();$("#stakeAmount").oninput=()=>syncStake($("#stakeAmount").value);
  if($("#stakeSlider")){$("#stakeSlider").onclick=e=>e.stopPropagation();$("#stakeSlider").oninput=()=>syncStake($("#stakeSlider").value)}
 }
 $("#sourcePick").onclick=openStakePicker;
 $("#centerPlus").onclick=openStakePicker;
 $("#targetPick").onclick=()=>{if(!sourceMode){toast("Сначала выбери ставку");return}openCatalog()};
 $$(".quick-multiplier").forEach(btn=>btn.onclick=()=>chooseMultiplier(Number(btn.dataset.multiplier)));
 $("#applyCustomMultiplier").onclick=chooseCustomMultiplier;
 $("#customMultiplier").onkeydown=e=>{if(e.key==="Enter")chooseCustomMultiplier()};
 $("#doUpgrade").onclick=doUpgrade;
}
function modal(title,content){
 $("#modal").innerHTML='<div class="modal-back" id="modalBack"><div class="modal-sheet"><div class="modal-head"><b>'+title+'</b><button id="closeModal" class="balance">✕</button></div>'+content+'</div></div>';
 $("#closeModal").onclick=()=>$("#modal").innerHTML="";
 $("#modalBack").onclick=e=>{if(e.target.id==="modalBack")$("#modal").innerHTML=""};
}
function inventoryUnits(){
 const units=[];
 for(const x of state?.inventory||[])for(let i=0;i<Number(x.quantity||0);i++)units.push({...item(x.key),...x,unit:i+1});
 return units;
}
function openStakePicker(){
 const inv=inventoryUnits();
 const inventory=inv.length?'<div class="section-title">ПОДАРКИ</div><div class="grid">'+inv.map(x=>giftCard(x)).join("")+'</div>':'<div class="empty">Инвентарь пуст</div>';
 modal("СТАВКА",'<button class="action" id="chooseStars">⭐ ИГРАТЬ ЗА ЗВЁЗДЫ</button>'+inventory);
 $("#chooseStars").onclick=()=>{sourceMode="stars";selectedSource="";$("#modal").innerHTML="";render()};
 $$("#modal .gift").forEach(btn=>btn.onclick=()=>{sourceMode="gift";selectedSource=btn.dataset.key;$("#modal").innerHTML="";render()});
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
 const kinds=sourceMode==="stars"?[["all","Все"],["regular","Подарки"],["nft","NFT"],["stars","Звёзды"]]:[["all","Все"],["regular","Подарки"],["nft","NFT"]];
 const kindMarkup='<div class="filter-row target-kinds">'+kinds.map(([key,label],i)=>'<button class="filter '+(i===0?'active':'')+'" data-kind="'+key+'">'+label+'</button>').join("")+'</div>';
 const multMarkup='<div class="filter-row target-multipliers"><button class="filter active" data-mult="all">Любой x</button><button class="filter" data-mult="1.5">x1.5</button><button class="filter" data-mult="2">x2</button><button class="filter" data-mult="3">x3</button></div>';
 const renderTargets=list=>list.length?'<div class="grid" id="catalogGrid">'+list.map(x=>giftCard(x,false,base)).join("")+'</div>':'<div class="empty">Нет подходящих целей с таким множителем</div>';
 modal("ВЫБОР ЦЕЛИ",kindMarkup+multMarkup+'<input class="field" id="searchGift" placeholder="Поиск подарка или NFT"><div id="targetResults">'+renderTargets(allowed)+'</div>');
 const bindTargets=()=>{$$("#catalogGrid .gift").forEach(btn=>btn.onclick=()=>{const chosen=item(btn.dataset.key);if(chosen&&isNft(chosen))warmImage(chosen);selectedTarget=btn.dataset.key;$("#modal").innerHTML="";render()})};
 const show=()=>{
  let list=allowed.filter(x=>targetKind==="all"||(targetKind==="nft"?isNft(x):targetKind==="regular"?(!isNft(x)&&x.type!=="stars"):x.type===targetKind));
  if(targetMultiplier!=="all"){const m=Number(targetMultiplier);list=list.filter(x=>{const ratio=targetValue(x)/base;return ratio>=m*.90&&ratio<=m*1.10})}
  const q=($("#searchGift")?.value||"").toLowerCase();list=list.filter(x=>String(x.name||"").toLowerCase().includes(q));
  $("#targetResults").innerHTML=renderTargets(list);bindTargets();
 };
 $$(".target-kinds .filter").forEach(btn=>btn.onclick=()=>{targetKind=btn.dataset.kind;$(".target-kinds .active")?.classList.remove("active");btn.classList.add("active");show()});
 $$(".target-multipliers .filter").forEach(btn=>btn.onclick=()=>{targetMultiplier=btn.dataset.mult;$(".target-multipliers .active")?.classList.remove("active");btn.classList.add("active");show()});
 $("#searchGift").oninput=show;bindTargets();
}
async function spinPointer(serverAngle){
 const pointer=$("#roulettePointer");if(!pointer)return;
 const finalAngle=Number.isFinite(Number(serverAngle))?((Number(serverAngle)%360)+360)%360:180;
 pointer.style.transition="none";
 pointer.style.transform="rotate(0deg)";
 void pointer.offsetWidth;
 const stop=720+finalAngle;
 const anim=pointer.animate(
  [{transform:"rotate(0deg)"},{transform:"rotate("+stop+"deg)"}],
  {duration:4300,easing:"cubic-bezier(.10,.72,.08,1)",fill:"forwards"}
 );
 await anim.finished;
 pointer.style.transform="rotate("+finalAngle+"deg)";
 anim.cancel();
 await new Promise(r=>setTimeout(r,850));
 pointer.style.transition="transform .55s cubic-bezier(.2,.7,.2,1)";
 pointer.style.transform="rotate(0deg)";
 await new Promise(r=>setTimeout(r,570));
 pointer.style.transition="";
}
async function doUpgrade(){
 if(busy||!canPlay())return;
 busy=true;const button=$("#doUpgrade");if(button)button.disabled=true;
 try{
  const starTarget=sourceMode==="stars"&&selectedTarget.startsWith("stars_");
  const payload=sourceMode==="stars"?(starTarget?{target:"stars",targetMultiplier:Number(selectedTarget.slice(6)),stakeStars:stake}:{target:selectedTarget,stakeStars:stake}):{source:selectedSource,target:selectedTarget,stakeStars:0};
  const previousMode=sourceMode,previousSource=selectedSource,previousStake=stake;
  const d=await api("/api/upgrader/upgrade",payload);
  await spinPointer(d.wheelAngle);
  selectedTarget="";
  await refresh();
  if(d.won&&!starTarget&&d.target){
   sourceMode="";selectedSource="";
   const prize=item(d.target);
   if(prize)showWinModal(prize,d.chance);
   else toast(d.result||"Поздравляем с выигрышем!");
  }else{
   sourceMode=previousMode;selectedSource=previousSource;stake=previousStake;
   if(previousMode==="gift"&&!(state.inventory||[]).some(x=>x.key===previousSource&&Number(x.quantity)>0)){sourceMode="";selectedSource=""}
   toast(d.won?(d.result||"Апгрейд успешен."):(d.result||"Не повезло"));
  }
 }catch(e){toast(e.message)}
 finally{busy=false;render()}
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
  $("#modal").innerHTML="";sourceMode="gift";selectedSource=prize.key;selectedTarget="";page="upgrade";render();
 };
}
function inventoryPage(){
 const units=inventoryUnits(),nfts=units.filter(isNft),sellable=units.filter(x=>!isNft(x));
 const cards=units.map(x=>'<div class="inventory-item"><div class="inventory-art">'+art(x)+'</div><div class="inventory-info"><b>'+esc(x.name||x.key)+'</b><small>'+money(x.valueStars||x.value)+' ⭐</small></div><div class="inventory-actions">'+(isNft(x)?'<button class="small-action" data-claim="'+esc(x.key)+'">Выдать</button>':'')+'<button class="small-action" data-sell="'+esc(x.key)+'">Продать</button><button class="small-action" data-play="'+esc(x.key)+'">Апгрейд</button></div></div>').join("");
 $("#view").innerHTML=heading("ИНВЕНТАРЬ")+'<section class="panel inventory-summary"><b>'+units.length+' предметов</b><span>'+nfts.length+' NFT · '+sellable.length+' подарков</span></section>'+ (cards||'<div class="empty">Пока пусто</div>');
 $$("[data-sell]").forEach(btn=>btn.onclick=async()=>{try{const d=await api("/api/upgrader/inventory/sell",{key:btn.dataset.sell});toast("Продано за "+money(d.amount)+" ⭐");await refresh()}catch(e){toast(e.message)}});
 $$("[data-play]").forEach(btn=>btn.onclick=()=>{sourceMode="gift";selectedSource=btn.dataset.play;selectedTarget="";page="upgrade";render()});
 $$("[data-claim]").forEach(btn=>btn.onclick=async()=>{try{const d=await api("/api/upgrader/claim",{key:btn.dataset.claim});toast(d.message||"Заявка отправлена");await refresh()}catch(e){toast(e.message)}});
}
function marketPage(){
 const regular=catalog.filter(x=>x.type==="regular"),nfts=catalog.filter(isNft).sort((a,b)=>targetValue(a)-targetValue(b));
 const nftCards=nfts.map(x=>'<div class="market-card" data-market-name="'+esc(x.name)+'">'+art(x,true)+'<b>'+esc(x.name)+'</b><small>Флор: '+(x.marketPrice?money(x.marketPrice)+" "+esc(x.marketCurrency||""):"нет лотов")+'</small><em>≈ '+money(x.valueStars)+' ⭐'+(x.marketName?" · "+esc(x.marketName):"")+'</em></div>').join("");
 const regularCards=regular.map(x=>giftCard(x,false)).join("");
 $("#view").innerHTML=heading("МАРКЕТ")+'<div class="market-stats"><span>Подарки <b>'+regular.length+'</b></span><span>NFT-модели <b>'+nfts.length+'</b></span></div><div class="market-updated">Рыночные цены · '+(catalogUpdatedAt?new Date(catalogUpdatedAt).toLocaleString("ru-RU"):"обновляются автоматически")+'</div><input class="field" id="marketSearch" placeholder="Найти подарок или NFT"><div class="section-title">ОБЫЧНЫЕ ПОДАРКИ</div><div class="grid" id="marketRegular">'+regularCards+'</div><div class="section-title">NFT · МИНИМАЛЬНЫЕ ЦЕНЫ</div><div class="market-grid" id="marketNfts">'+(nftCards||'<div class="empty">Нет актуальных рыночных лотов</div>')+'</div>';
 $("#marketSearch").oninput=()=>{const q=$("#marketSearch").value.toLowerCase();$$('#marketRegular .gift').forEach(btn=>btn.hidden=!btn.textContent.toLowerCase().includes(q));$$('#marketNfts .market-card').forEach(card=>card.hidden=!card.dataset.marketName.toLowerCase().includes(q))};
 document.querySelectorAll("#marketRegular .gift").forEach(btn=>btn.onclick=()=>buy(btn.dataset.key));
}
async function buy(key){
 const x=catalog.find(g=>g.key===key);if(!x||!x.canBuy){toast("Недоступно для покупки");return}
 modal("КУПИТЬ",'<div class="purchase-preview">'+art(x)+'<b>'+esc(x.name)+'</b><span>'+money(x.valueStars)+' ⭐</span></div><button class="action" id="buyConfirm">ПОДТВЕРДИТЬ</button>');
 $("#buyConfirm").onclick=async()=>{try{await api("/api/upgrader/market/buy",{key,quantity:1});$("#modal").innerHTML="";toast("Добавлено в инвентарь");await refresh()}catch(e){toast(e.message)}};
}
function profilePage(){
 const s=state?.stats||{};
 $("#view").innerHTML=heading("ПРОФИЛЬ",esc(state?.user?.name||"Игрок"))
 +'<section class="panel profile-hero"><div class="section-title">ТВОЙ ПРОФИЛЬ</div><h1 class="gold">'+money(state?.starBalance)+' ⭐</h1><small>Текущий баланс</small></section>'
 +'<div class="profile-stats"><div class="profile-stat"><small>ПОТРАЧЕНО</small><b>'+money(s.turnover)+' ⭐</b></div><div class="profile-stat"><small>ПОБЕДЫ</small><b>'+money(s.wins)+'</b></div><div class="profile-stat"><small>ШАНС ПОБЕДЫ</small><b>'+Number(s.winRate||0).toLocaleString("ru-RU")+'%</b></div><div class="profile-stat"><small>ВСЕГО РАУНДОВ</small><b>'+money(s.rounds)+'</b></div><div class="profile-stat"><small>САМЫЙ ДОРОГОЙ ВЫИГРЫШ</small><b>'+money(s.biggestWin)+' ⭐</b></div><div class="profile-stat"><small>ЛЮБИМЫЙ РЕЖИМ</small><b>'+esc(s.favoriteGame||"Пока нет данных")+'</b></div></div>'
 +'<section class="panel"><b>ПРОМОКОД</b><input class="field" id="promoCode" placeholder="Промокод"><button class="action" id="redeemPromo">АКТИВИРОВАТЬ</button></section>'
 +'<div class="section-title">ИСТОРИЯ</div><section class="panel">'+((state?.history||[]).map(x=>'<div class="row"><div><b>'+esc(x.source)+' → '+esc(x.target)+'</b><small>'+esc(x.date||"")+'</small></div><b class="'+(x.won?"win":"loss")+'">'+(x.won?"ПОБЕДА":"ПРОИГРЫШ")+'</b></div>').join("")||'<div class="empty">История пуста</div>')+'</section>';
 $("#redeemPromo").onclick=async()=>{try{const d=await api("/api/upgrader/promo/redeem",{code:$("#promoCode").value});toast("Начислено "+money(d.amount)+" ⭐");await refresh()}catch(e){toast(e.message)}};
}
async function loadCatalog(onProgress=()=>{}){
 const d=await api("/api/upgrader/catalog");
 catalogUpdatedAt=d.updatedAt||"";
 catalog=(d.gifts||[]).filter(x=>x.key&&Number(x.valueStars)>0);
 if(!catalog.length)throw Error("Каталог пока недоступен.");
 await preloadNftImages(onProgress);
}
async function refresh(){state=await api("/api/upgrader/state");render()}
function bootProgress(done,total){const bar=$("#bootProgressBar"),label=$("#bootProgressText"),status=$("#bootStatus");if(!bar||!label)return;const pct=total?Math.round(done/total*100):100;bar.style.width=pct+"%";label.textContent=total?done+" / "+total+" NFT-картинок": "NFT-картинки не найдены";if(status)status.textContent=total?"Загружаем изображения подарков…":"Подготавливаем каталог…"}
async function init(){
 const boot=$("#bootScreen");
 try{await loadCatalog(bootProgress);if($("#bootStatus"))$("#bootStatus").textContent="Загружаем ваш инвентарь…";await refresh();if(boot){boot.classList.add("boot-ready");setTimeout(()=>boot.remove(),220)}}
 catch(e){if(boot)boot.remove();$("#view").innerHTML='<div class="error"><b>Не удалось открыть апгрейдер</b><br>'+esc(e.message)+'</div>';console.error(e)}
}
$$(".tab").forEach(btn=>btn.onclick=()=>{page=btn.dataset.page;render()});
init();
})();
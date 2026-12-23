// Gift Chance roulette + Mystery Box + quests + batch spins
const tg = window.Telegram?.WebApp;
tg?.ready(); tg?.expand();
const $ = id => document.getElementById(id);
const initData = tg?.initData || "";
let state = null, selected = [0], spinning = false, wheelRotation = 0, quickSpin = false, caseBusy = false, lastLanded = -1, lastWon = false;
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
async function api(path,method="GET",body=null){
  const headers={"X-Telegram-Init-Data":initData,"Accept":"application/json"};
  const options={method,headers,cache:"no-store"};
  if(body!==null){headers["Content-Type"]="application/json; charset=utf-8";options.body=JSON.stringify(body);}
  const response=await fetch(path,options),data=await response.json();
  if(!response.ok)throw new Error(data.error||"Не удалось выполнить запрос.");
  return data;
}
function polar(radius,degrees){const r=degrees*Math.PI/180;return{x:160+radius*Math.cos(r),y:160+radius*Math.sin(r)};}
function sectorPath(index){const center=-90+index*36,start=polar(145,center-18),end=polar(145,center+18);return `M 160 160 L ${start.x.toFixed(2)} ${start.y.toFixed(2)} A 145 145 0 0 1 ${end.x.toFixed(2)} ${end.y.toFixed(2)} Z`;}
function renderWheel(active=-1,landed=lastLanded,won=lastWon){
  const rotor=$("wheelRotor");if(!rotor)return;
  const sectors=Array.from({length:10},(_,i)=>{
    const guess=selected[0]===i,label=polar(99,-90+i*36),fill=guess?"#168653":(i%2?"#392650":"#50336d"),cls=[guess?"chosen":"",i===active?"active":"",i===landed?(won?"landed-win":"landed-lose"):""].join(" ");
    return `<g class="wheel-sector ${cls}" data-cell="${i}"><path d="${sectorPath(i)}" fill="${fill}" stroke="#f0d18a" stroke-width="2.5"/><text x="${label.x.toFixed(2)}" y="${(label.y+5).toFixed(2)}" text-anchor="middle">${String(i+1).padStart(2,"0")}</text><circle cx="${polar(125,-90+i*36).x.toFixed(2)}" cy="${polar(125,-90+i*36).y.toFixed(2)}" r="3.5" fill="#ffe5a0"/></g>`;
  }).join("");
  rotor.innerHTML=`<svg viewBox="0 0 320 320" role="img" aria-label="Рулетка из десяти секторов">${sectors}<circle cx="160" cy="160" r="35" fill="#171027" stroke="#f4d58c" stroke-width="5"/><circle cx="160" cy="160" r="25" fill="#d9a64e"/><text x="160" y="166" text-anchor="middle" class="wheel-center-fallback">🎁</text><image href="/roulette/bot-avatar" x="138" y="138" width="44" height="44" preserveAspectRatio="xMidYMid slice"/></svg>`;
}
function selectedSpinCount(){
  const raw=Number.parseInt($("spinCount").value||"1",10);
  return Math.max(1,Math.min(100,Number.isFinite(raw)?raw:1));
}
function updateControls(){
  $("tickets").textContent=state?state.tickets:"—";
  $("chance").textContent=state?state.winChance+"%":"20%";
  const count=selectedSpinCount(),tickets=state?.tickets||0;
  $("spinCount").max=String(Math.max(1,Math.min(100,tickets)));
  $("spinCost").textContent=`Стоимость: ${count} ${count===1?"билет":"билетов"}`;
  $("spin").disabled=spinning||!state||!state.rouletteEnabled||tickets<1||count>tickets;
  $("guess").disabled=spinning||!state?.rouletteEnabled;
  $("spinCount").disabled=spinning||!state?.rouletteEnabled;
  $("quickSpin").disabled=spinning;
  if(!$("openCase").dataset.busy){
    const available=!!state?.mysteryAvailable;
    $("openCase").disabled=caseBusy||!available;
    $("openCase").textContent=available?"🔓 ОТКРЫТЬ КЕЙС":"НЕТ ПОПЫТОК";
  }
  $("mysteryAttempts").textContent=state?`Бесплатная попытка сегодня: ${state.mysteryDailyFree?"доступна":"использована"} · Дополнительные: ${state.mysteryBonusAttempts||0}`:"Загрузка попыток…";
}
function renderHistory(items){
  $("history").innerHTML=items.length?items.map(item=>{
    const d=new Date(item.date),date=Number.isNaN(d.getTime())?item.date:d.toLocaleString("ru-RU");
    return `<div class="history-item"><div><strong>${item.won?"🎁 "+String(item.giftName):"🌙 Без выигрыша"}</strong><small>${date} · сектор ${Number.isInteger(item.cell)?item.cell+1:"—"}</small></div><span class="${item.won?"win":"lose"}">${item.won?"ПОБЕДА":"МИМО"}</span></div>`;
  }).join(""):'<p class="empty">История пока пуста</p>';
}
function renderQuests(quests=[]){
  const names={invite_3:"Пригласи 3 новых участников в канал",messages_500:"Напиши 500 сообщений в чате"};
  $("questList").innerHTML=quests.map(q=>{
    const progress=Math.min(q.target,Math.max(0,q.progress||0)),percent=Math.round(progress/q.target*100);
    return `<article class="quest-card">
      <div class="quest-top"><strong>${names[q.key]||q.title}</strong><span class="quest-reward">+1 попытка</span></div>
      <div class="quest-progress-line"><span>${progress} / ${q.target}</span><b>${q.claimed?"ВЫПОЛНЕНО":percent+"%"}</b></div>
      <div class="quest-track"><i style="width:${percent}%"></i></div>
      <small>${q.claimed?"Награда уже начислена":"Выполни задание — попытка начислится автоматически."}</small>
    </article>`;
  }).join("");
}
async function load(){
  try{
    state=await api("/api/roulette/state");renderHistory(state.history||[]);renderQuests(state.mysteryQuests||[]);updateControls();
    $("status").textContent=!state.rouletteEnabled?"Рулетка временно отключена администрацией.":state.tickets<1?"Билеты закончились. Приглашай друзей командой /invite.":"Передвинь зелёный указатель и запускай колесо!";
    $("guessValue").textContent="СЕКТОР "+(selected[0]+1);
    $("guess").value=String(selected[0]);renderWheel();
  }catch(e){$("status").textContent=e.message;$("spin").disabled=true;$("openCase").disabled=true;}
}
function setTab(tab){
  $("roulettePanel").classList.toggle("hidden",tab!=="roulettePanel");
  $("mysteryPanel").classList.toggle("hidden",tab!=="mysteryPanel");
  document.querySelectorAll(".game-tab").forEach(b=>b.classList.toggle("active",b.dataset.tab===tab));
}
document.querySelectorAll(".game-tab").forEach(b=>b.addEventListener("click",()=>setTab(b.dataset.tab)));
$("guess").addEventListener("input",()=>{
  if(spinning)return;selected=[Number($("guess").value)];lastLanded=-1;$("guessValue").textContent="СЕКТОР "+(selected[0]+1);renderWheel();
});
$("spinCount").addEventListener("input",updateControls);
async function animateToCell(target,fast=false,won=false){
  const rotor=$("wheelRotor"),duration=fast?760:3000,current=((wheelRotation%360)+360)%360,needed=(360-target*36-current+360)%360;
  wheelRotation+=360*(fast?3:5)+needed;
  rotor.style.transition=`transform ${duration}ms ${fast?"cubic-bezier(.18,.72,.16,1)":"cubic-bezier(.10,.72,.08,1)"}`;
  rotor.style.transform=`rotate(${wheelRotation}deg)`;
  await sleep(duration+100);
  lastLanded=target;lastWon=!!won;renderWheel(-1,target,won);
  rotor.style.transition="transform 260ms ease-out";rotor.style.transform="rotate(0deg)";
  await sleep(280);rotor.style.transition="none";wheelRotation=0;
}
function showResult(data){
  $("result").className="result "+(data.won?"success":"failure");$("resultIcon").textContent=data.won?"🎉":"😿";$("resultTitle").textContent=data.won?"Поздравляем!":"В этот раз мимо";
  $("resultText").textContent=data.won?"Тебе выпал подарок: "+data.giftName:"Стрелка остановилась на другом секторе. Подарок не выпал!";
  $("result").classList.remove("hidden");
}
async function spin(){
  if(spinning||!state||!state.rouletteEnabled||state.tickets<1)return;
  const requested=selectedSpinCount();
  if(requested>state.tickets){$("status").textContent="У тебя недостаточно билетов для такого количества прокруток.";return;}
  spinning=true;updateControls();$("result").classList.add("hidden");
  const wins=[];let lastData=null,completed=0;
  try{
    for(let i=0;i<requested;i++){
      $("spin").textContent=requested>1?`ПРОКРУТКА ${i+1} ИЗ ${requested}…`:"КОЛЕСО КРУТИТСЯ…";
      $("status").textContent=requested>1?`Быстрая прокрутка ${i+1}/${requested}`:"Колесо набирает скорость…";
      const data=await api(`/api/roulette/spin/${encodeURIComponent(JSON.stringify([selected[0]]))}`,"POST");
      lastData=data;completed++;state.tickets=data.tickets;updateControls();
      if(data.won)wins.push(data.giftName||"Подарок");
      await animateToCell(data.cell,requested>1||quickSpin,data.won);
      try{await api("/api/roulette/announce","POST",{attemptId:data.attemptId});}
      catch(announceError){console.warn("Не удалось отправить объявление о результате",announceError);}
      if(requested>1)$("status").textContent=`Готово ${completed}/${requested}. Выигрышей: ${wins.length}. Осталось билетов: ${state.tickets}.`;
      if(i+1<requested)await sleep(100);
    }
    if(lastData)showResult(lastData);
    await load();
    $("status").textContent=requested>1?
      `Завершено: ${completed} из ${requested}. Выигрышей: ${wins.length}${wins.length?" ("+wins.join(", ")+")":""}. Осталось билетов: ${state.tickets}.`:
      (state.tickets>0?"Можешь попробовать ещё раз.":"Билеты закончились. Приглашай друзей!");
  }catch(e){
    $("status").textContent=`Выполнено ${completed} из ${requested}. ${e.message}`;
    await load();
  }finally{spinning=false;$("spin").textContent="🎡 КРУТИТЬ";updateControls();}
}
$("spin").addEventListener("click",spin);
$("quickSpin").addEventListener("click",()=>{quickSpin=!quickSpin;$("quickSpin").textContent=quickSpin?"⚡ Быстрое вращение: ВКЛ":"⚡ Быстрое вращение: ВЫКЛ";$("quickSpin").classList.toggle("quick-on",quickSpin);});
async function openCase(){
  if(caseBusy||!state?.mysteryAvailable)return;
  caseBusy=true;$("openCase").dataset.busy="1";$("openCase").disabled=true;$("openCase").textContent="КЕЙС ОТКРЫВАЕТСЯ…";$("caseResult").classList.add("hidden");
  $("caseStage").classList.remove("opened");$("caseStage").classList.add("opening");
  try{
    await sleep(1450);
    const data=await api("/api/roulette/mystery","POST",{});
    $("caseStage").classList.remove("opening");$("caseStage").classList.add("opened");await sleep(550);
    $("caseResult").className="result "+(data.won?"success":"failure");$("caseResultIcon").textContent=data.won?"✨":"😿";$("caseResultTitle").textContent=data.won?"НЕВЕРОЯТНО!":"КЕЙС ПУСТОЙ";
    $("caseResultText").textContent=data.won?"Тебе выпало: "+data.giftName:"В этот раз ничего не выпало. Попробуй выполнить задания или приходи завтра!";
    $("caseResult").classList.remove("hidden");
    await load();
  }catch(e){
    $("caseStage").classList.remove("opening");$("caseResult").className="result failure";$("caseResultIcon").textContent="⚠️";$("caseResultTitle").textContent="Не удалось открыть";$("caseResultText").textContent=e.message;$("caseResult").classList.remove("hidden");
  }finally{caseBusy=false;delete $("openCase").dataset.busy;updateControls();}
}
$("openCase").addEventListener("click",openCase);
$("guess").value="0";renderWheel();
if(new URLSearchParams(window.location.search).get("tab")==="mystery")setTab("mysteryPanel");
load();

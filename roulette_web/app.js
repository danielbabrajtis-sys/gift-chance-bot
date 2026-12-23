// Gift Chance roulette + Mystery Box build 2026-12-24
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
function updateControls(){
  $("tickets").textContent=state?state.tickets:"—";
  $("chance").textContent=state?state.winChance+"%":"20%";
  $("spin").disabled=spinning||!state||!state.rouletteEnabled||state.tickets<1;
  $("guess").disabled=spinning||!state?.rouletteEnabled;
  $("quickSpin").disabled=spinning;
}
function renderHistory(items){
  $("history").innerHTML=items.length?items.map(item=>{
    const d=new Date(item.date),date=Number.isNaN(d.getTime())?item.date:d.toLocaleString("ru-RU");
    return `<div class="history-item"><div><strong>${item.won?"🎁 "+String(item.giftName):"🌙 Без выигрыша"}</strong><small>${date} · сектор ${Number.isInteger(item.cell)?item.cell+1:"—"}</small></div><span class="${item.won?"win":"lose"}">${item.won?"ПОБЕДА":"МИМО"}</span></div>`;
  }).join(""):'<p class="empty">История пока пуста</p>';
}
async function load(){
  try{
    state=await api("/api/roulette/state");renderHistory(state.history||[]);updateControls();
    $("status").textContent=!state.rouletteEnabled?"Рулетка временно отключена администрацией.":state.tickets<1?"Билеты закончились. Приглашай друзей командой /invite.":"Передвинь зелёный указатель и запускай колесо!";
    $("guessValue").textContent="СЕКТОР "+(selected[0]+1);
    $("guess").value=String(selected[0]);renderWheel();
    $("openCase").disabled=!state.mysteryAvailable;
    if(!state.mysteryAvailable)$("openCase").textContent="ПРИХОДИ ЗАВТРА";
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
async function animateToCell(target,fast=false,won=false){
  const rotor=$("wheelRotor"),duration=fast?1600:4800,current=((wheelRotation%360)+360)%360,needed=(360-target*36-current+360)%360;
  wheelRotation+=360*(fast?4:6)+needed;rotor.style.transition=`transform ${duration}ms ${fast?"cubic-bezier(.18,.72,.16,1)":"cubic-bezier(.10,.72,.08,1)"}`;rotor.style.transform=`rotate(${wheelRotation}deg)`;
  await sleep(duration+150);renderWheel(-1,target,won);rotor.style.transition="none";rotor.style.transform=`rotate(${wheelRotation}deg)`;
}
function showResult(data){
  $("result").className="result "+(data.won?"success":"failure");$("resultIcon").textContent=data.won?"🎉":"😿";$("resultTitle").textContent=data.won?"Поздравляем!":"В этот раз мимо";
  $("resultText").textContent=data.won?"Тебе выпал подарок: "+data.giftName:"Стрелка остановилась на другом секторе. Подарок не выпал!";
  $("result").classList.remove("hidden");
}
async function spin(){
  if(spinning||!state||!state.rouletteEnabled||state.tickets<1)return;
  spinning=true;updateControls();$("spin").textContent="КОЛЕСО КРУТИТСЯ…";$("status").textContent="Колесо набирает скорость…";$("result").classList.add("hidden");
  try{
    const data=await api(`/api/roulette/spin/${encodeURIComponent(JSON.stringify([selected[0]]))}`,"POST");
    lastLanded=data.cell;lastWon=!!data.won;
    await animateToCell(data.cell,quickSpin,data.won);
    await api("/api/roulette/announce","POST",{attemptId:data.attemptId});
    state.tickets=data.tickets;showResult(data);$("status").textContent=data.tickets>0?"Можешь попробовать ещё раз.":"Билеты закончились. Приглашай друзей!";
    await load();
  }catch(e){$("status").textContent=e.message;}
  finally{spinning=false;$("spin").textContent="🎡 КРУТИТЬ ЗА 1 БИЛЕТ";updateControls();}
}
$("spin").addEventListener("click",spin);
$("quickSpin").addEventListener("click",()=>{quickSpin=!quickSpin;$("quickSpin").textContent=quickSpin?"⚡ Быстрое вращение: ВКЛ":"⚡ Быстрое вращение: ВЫКЛ";$("quickSpin").classList.toggle("quick-on",quickSpin);});
async function openCase(){
  if(caseBusy)return;caseBusy=true;$("openCase").disabled=true;$("openCase").textContent="КЕЙС ОТКРЫВАЕТСЯ…";$("caseResult").classList.add("hidden");
  $("caseStage").classList.remove("opened");$("caseStage").classList.add("opening");
  try{
    await sleep(1450);
    const data=await api("/api/roulette/mystery","POST",{});
    $("caseStage").classList.remove("opening");$("caseStage").classList.add("opened");await sleep(550);
    $("caseResult").className="result "+(data.won?"success":"failure");$("caseResultIcon").textContent=data.won?"✨":"😿";$("caseResultTitle").textContent=data.won?"НЕВЕРОЯТНО!":"КЕЙС ПУСТОЙ";
    $("caseResultText").textContent=data.won?"Тебе выпало: "+data.giftName:"В этот раз ничего не выпало. Возвращайся завтра!";
    $("caseResult").classList.remove("hidden");
    $("openCase").disabled=true;$("openCase").textContent="ПРИХОДИ ЗАВТРА";
  }catch(e){
    $("caseStage").classList.remove("opening");$("caseResult").className="result failure";$("caseResultIcon").textContent="⚠️";$("caseResultTitle").textContent="Не удалось открыть";$("caseResultText").textContent=e.message;$("caseResult").classList.remove("hidden");
  }finally{caseBusy=false;$("openCase").disabled=false;$("openCase").textContent="🔓 ОТКРЫТЬ КЕЙС";}
}
$("openCase").addEventListener("click",openCase);
$("guess").value="0";renderWheel();
if(new URLSearchParams(window.location.search).get("tab")==="mystery")setTab("mysteryPanel");
load();

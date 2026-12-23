const tg = window.Telegram?.WebApp;
tg?.ready(); tg?.expand();
const $ = id => document.getElementById(id);
const initData = tg?.initData || "";
let state = null, busy = false, lastResult = null;
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
async function api(path, method="GET", body=null) {
  const response = await fetch(path,{method,headers:{"X-Telegram-Init-Data":initData,"Content-Type":"application/json"},body:body?JSON.stringify(body):undefined});
  const data = await response.json();
  if(!response.ok) throw new Error(data.error || "Ошибка запроса");
  return data;
}
function drawWheel(active=-1, guessed=Number($("guess").value), finalClass="") {
  $("wheel").innerHTML = Array.from({length:10},(_,i)=>`<div class="sector ${i===guessed?"guessed":""} ${i===active?"active":""} ${i===active?finalClass:""}"><small>${String(i+1).padStart(2,"0")}</small><b>${i===guessed?"✓":"◆"}</b></div>`).join("");
}
function updateState() {
  $("tickets").textContent=state?state.tickets:"—";
  $("referrals").textContent=state?state.referrals:"—";
  $("chance").textContent=state?Math.round(state.winChance*100)+"%":"25%";
  $("disabledNotice").classList.toggle("hidden",!state||state.enabled);
  $("spin").disabled=busy||!state||state.tickets<1||!state.enabled;
}
function setTab(tab) {
  $("roulettePanel").classList.toggle("hidden",tab!=="roulette");
  $("mysteryPanel").classList.toggle("hidden",tab!=="mystery");
  document.querySelectorAll(".tab").forEach(b=>b.classList.toggle("active",b.dataset.tab===tab));
}
document.querySelectorAll(".tab").forEach(b=>b.addEventListener("click",()=>setTab(b.dataset.tab)));
$("guess").addEventListener("input",()=>{
  $("guessValue").textContent="СЕКТОР "+(Number($("guess").value)+1);
  drawWheel();
});
async function load() {
  try {
    state=await api("/api/state");
    $("user").textContent=state.user?.name||"Игрок";
    updateState();
    drawWheel();
  } catch(e) {
    $("user").textContent="Открой через Telegram";
    $("result").className="result failure"; $("result").textContent=e.message; $("result").classList.remove("hidden");
    $("spin").disabled=true; $("openCase").disabled=true;
  }
}
async function animateWheel(target,won) {
  const guessed=Number($("guess").value), total=24+target;
  for(let n=0;n<=total;n++) {
    drawWheel(n%10,guessed);
    await sleep(n<total-7?65:100+(n-(total-7))*55);
  }
  drawWheel(target,guessed,won?"won":"lost");
}
$("spin").addEventListener("click",async()=>{
  if(busy||!state||state.tickets<1||!state.enabled)return;
  busy=true; updateState(); $("spin").textContent="РУЛЕТКА КРУТИТСЯ…"; $("result").classList.add("hidden");
  const guess=Number($("guess").value);
  try {
    const result=await api("/api/spin","POST",{green_cells:[guess]});
    await animateWheel(result.cell,result.won);
    try{await api("/api/announce","POST",{});}catch(e){console.warn("Не удалось опубликовать результат",e);}
    state.tickets=result.tickets; updateState();
    $("result").className="result "+(result.won?"success":"failure");
    $("result").textContent=result.won?"🎉 ПОБЕДА! "+result.gift:"😿 Стрелка остановилась на другом секторе. В этот раз без подарка!";
    $("result").classList.remove("hidden");
  } catch(e) {
    $("result").className="result failure"; $("result").textContent=e.message; $("result").classList.remove("hidden");
  } finally {busy=false; $("spin").textContent="🎰 КРУТИТЬ РУЛЕТКУ · 1 БИЛЕТ"; updateState();}
});
$("openCase").addEventListener("click",async()=>{
  if(busy)return;
  busy=true; $("openCase").disabled=true; $("openCase").textContent="ОТКРЫВАЕМ…"; $("caseResult").classList.add("hidden");
  $("caseStage").classList.remove("opened"); $("caseStage").classList.add("opening");
  try {
    await sleep(1150);
    const result=await api("/api/mystery","POST",{});
    $("caseStage").classList.remove("opening"); $("caseStage").classList.add("opened");
    await sleep(500);
    $("caseResult").className="result "+(result.won?"success":"failure");
    $("caseResult").textContent=result.won?"✨ НЕВЕРОЯТНО! "+result.gift+" выпал из кейса!":"😿 Кейс пустой. Попробуй завтра или выполни задания в /quests.";
    $("caseResult").classList.remove("hidden");
  } catch(e) {
    $("caseStage").classList.remove("opening");
    $("caseResult").className="result failure"; $("caseResult").textContent=e.message; $("caseResult").classList.remove("hidden");
  } finally {
    busy=false; $("openCase").disabled=false; $("openCase").textContent="🔓 ОТКРЫТЬ КЕЙС";
  }
});
drawWheel(); load();

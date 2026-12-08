
const tg = window.Telegram?.WebApp;
tg?.ready();
tg?.expand();
const $ = id => document.getElementById(id);
let state = null;
const initData = tg?.initData || '';

async function api(path, method = 'GET', body = null) {
  const response = await fetch(path, {
    method,
    headers: {
      'X-Telegram-Init-Data': initData,
      'Content-Type': 'application/json'
    },
    body: body ? JSON.stringify(body) : undefined
  });
  const data = await response.json();
  if (!response.ok) throw Error(data.error || 'Ошибка запроса');
  return data;
}

function gift(key) {
  return state?.gifts.find(item => item.key === key);
}

function allowed(sourceKey, targetKey) {
  const source = gift(sourceKey);
  const target = gift(targetKey);

  if (!source || !target || sourceKey === targetKey || target.value <= source.value) {
    return false;
  }

  if (
    (sourceKey === 'nft' || sourceKey.startsWith('nft_')) &&
    (targetKey === 'nft' || targetKey.startsWith('nft_'))
  ) {
    return target.value >= source.value + 100;
  }

  return true;
}

function chanceFor(sourceKey, targetKey) {
  const source = gift(sourceKey);
  const target = gift(targetKey);

  if (!source || !target || !allowed(sourceKey, targetKey)) return 0;

  const gap = target.value - source.value;

  if (gap <= 10) return 0.65;
  if (gap <= 35) return 0.25;
  if (gap <= 100) return 0.10;
  if (gap <= 500) return 0.03;

  return 0.005;
}

function refreshTargets(preferredTarget = null) {
  if (!state) return;

  const sourceKey = $('source').value;
  const oldTarget = preferredTarget || $('target').value;
  const targets = state.gifts.filter(item => allowed(sourceKey, item.key));

  $('target').innerHTML =
    '<option value="">Выбери цель дороже ставки</option>' +
    targets.map(item =>
      `<option value="${item.key}">${item.emoji} ${item.name} · ${item.value} ⭐</option>`
    ).join('');

  if (targets.some(item => item.key === oldTarget)) {
    $('target').value = oldTarget;
  } else if (targets.length) {
    $('target').value = targets[0].key;
  }

  refreshChance();
}

function refreshChance() {
  if (!state) return;

  const sourceKey = $('source').value;
  const targetKey = $('target').value;
  const source = gift(sourceKey);
  const target = gift(targetKey);

  $('sourceIcon').textContent = source?.emoji || '🎁';
  $('sourceName').textContent = source
    ? `${source.name} · ${source.value} ⭐`
    : 'Выбери предмет';

  $('targetIcon').textContent = target?.emoji || '💎';
  $('targetName').textContent = target
    ? `${target.name} · ${target.value} ⭐`
    : 'Нет подходящей цели';

  const rawChance = chanceFor(sourceKey, targetKey);
  const chance = state.lossesOnly ? 0 : rawChance;

  $('chance').textContent = target
    ? `${Math.round(chance * 1000) / 10}%`
    : '—';

  $('bar').style.width = `${chance * 100}%`;

  const hasSource = state.inventory.some(
    item => item.key === sourceKey && item.quantity > 0
  );

  $('upgrade').disabled =
    !state.enabled || !hasSource || !allowed(sourceKey, targetKey);

  if (!state.enabled) {
    $('result').textContent = 'Апгрейдер временно отключён владельцем.';
  } else if (state.lossesOnly) {
    $('result').textContent =
      'Включён специальный режим: победы отключены, поставленный предмет будет потерян.';
  } else if (source && !target) {
    $('result').textContent =
      'Для этого предмета пока нет подходящей цели дороже него.';
  }
}

function render() {
  $('user').textContent = state.user.name;

  const inventory = state.inventory;

  $('items').innerHTML = inventory.length
    ? inventory.map(item =>
        `<div class="giftcard">
          <span class="emoji">${item.emoji}</span>
          <div>
            <b>${item.name}</b>
            <small>Стоимость: ${item.value} ⭐ · Количество: ${item.quantity}</small>
          </div>
        </div>`
      ).join('')
    : '<p>Инвентарь пуст. Попроси администратора начислить виртуальный предмет.</p>';

  const usable = inventory.filter(item => item.quantity > 0);

  $('source').innerHTML =
    '<option value="">Выбери ставку</option>' +
    usable.map(item =>
      `<option value="${item.key}">${item.emoji} ${item.name} · ${item.value} ⭐ ×${item.quantity}</option>`
    ).join('');

  if (usable.length) $('source').value = usable[0].key;

  refreshTargets();

  $('historyList').innerHTML = state.history.length
    ? state.history.map(attempt => {
        const source = gift(attempt.source);
        const target = gift(attempt.target);

        return `<div class="historyrow">
          <span>
            ${source?.emoji || '🎁'} ${source?.name || attempt.source}
            → ${target?.emoji || '🎁'} ${target?.name || attempt.target}
            <br>
            <small>${new Date(attempt.date).toLocaleString()}</small>
          </span>
          <b class="${attempt.won ? 'wintext' : 'losstext'}">
            ${attempt.won ? 'ПОБЕДА' : 'ПОРАЖЕНИЕ'} · ${Math.round(attempt.chance * 1000) / 10}%
          </b>
        </div>`;
      }).join('')
    : '<p>Попыток пока нет.</p>';
}

async function load() {
  try {
    state = await api('/api/state');
    render();
  } catch (error) {
    $('user').textContent = 'Открой через Telegram';
    $('result').classList.remove('hidden');
    $('result').textContent = error.message;
    $('upgrade').disabled = true;
  }
}

document.querySelectorAll('.tab').forEach(button => {
  button.onclick = () => {
    document.querySelectorAll('.tab').forEach(item =>
      item.classList.toggle('active', item === button)
    );

    document.querySelectorAll('main.panel').forEach(panel =>
      panel.classList.toggle('hidden', panel.id !== button.dataset.tab)
    );
  };
});

$('source').onchange = () => refreshTargets();
$('target').onchange = refreshChance;

$('upgrade').onclick = async () => {
  const button = $('upgrade');
  button.disabled = true;

  $('result').className = 'result';
  $('result').textContent = '⚡ Апгрейд запускается…';
  $('result').classList.remove('hidden');

  try {
    const result = await api('/api/upgrade', 'POST', {
      source: $('source').value,
      target: $('target').value
    });

    $('result').className = 'result ' + (result.won ? 'win' : '');
    $('result').textContent =
      (result.won ? '✨ ПОБЕДА! ' : '💥 ') + result.result;

    await load();
  } catch (error) {
    $('result').textContent = error.message;
  } finally {
    refreshChance();
  }
};

$('claim').onclick = async () => {
  try {
    const result = await api('/api/claim', 'POST', {});
    alert(result.message);
    await load();
  } catch (error) {
    alert(error.message);
  }
};

load();

let state = null;
let dialogs = [];
let origInfo = null;
let destInfo = null;
let selectedOrigTopicIds = new Set();
let customMapState = {};
let ws = null;

function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), 3600);
}

function escapeHtml(s) {
  return String(s ?? '').replace(/[&<>"']/g, m => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  }[m]));
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    toast('⚠ ' + (data.detail || 'Erro na requisição'));
    throw new Error(data.detail || 'Erro');
  }
  return data;
}

// ── AUTH FLOW ─────────────────────────────────────────────────────────────────

function setAuthMsg(txt, isErr = false) {
  const el = document.getElementById('authMsg');
  el.style.color = isErr ? '#f87171' : '#38bdf8';
  el.textContent = txt;
}

function resetAuthUI() {
  document.getElementById('authStep1').style.display = 'block';
  document.getElementById('authStepCode').style.display = 'none';
  document.getElementById('authStep2FA').style.display = 'none';
  setAuthMsg('');
}

async function tryExistingSession() {
  setAuthMsg('Verificando sessão...');
  try {
    const res = await api('/api/auth/check', {
      method: 'POST',
      body: JSON.stringify({
        api_id: Number(document.getElementById('lApiId').value),
        api_hash: document.getElementById('lApiHash').value,
        session_name: document.getElementById('lSession').value || 'minha_sessao',
      }),
    });
    if (res.status === 'authorized') {
      setAuthMsg('Autenticado! Carregando canais...');
      await onLoggedIn();
    } else {
      setAuthMsg('Sessão ainda não autenticada. Informe seu telefone abaixo para receber o código.', true);
    }
  } catch (e) {
    setAuthMsg(e.message, true);
  }
}

async function sendLoginCode() {
  const phone = document.getElementById('lPhone').value.trim();
  if (!phone) return setAuthMsg('Digite o telefone com DDI (ex: +5584999999999).', true);
  setAuthMsg('Enviando código no Telegram...');
  try {
    const res = await api('/api/auth/send_code', {
      method: 'POST',
      body: JSON.stringify({
        api_id: Number(document.getElementById('lApiId').value),
        api_hash: document.getElementById('lApiHash').value,
        session_name: document.getElementById('lSession').value || 'minha_sessao',
        phone,
      }),
    });
    if (res.status === 'authorized') {
      await onLoggedIn();
    } else {
      document.getElementById('authStep1').style.display = 'none';
      document.getElementById('authStepCode').style.display = 'block';
      setAuthMsg('Código enviado! Confira seu app do Telegram.');
    }
  } catch (e) {
    setAuthMsg(e.message, true);
  }
}

async function verifyCode() {
  const code = document.getElementById('lCode').value.trim();
  if (!code) return setAuthMsg('Digite o código recebido.', true);
  setAuthMsg('Validando código...');
  try {
    const res = await api('/api/auth/verify_code', {
      method: 'POST',
      body: JSON.stringify({ code }),
    });
    if (res.status === '2fa_required') {
      document.getElementById('authStepCode').style.display = 'none';
      document.getElementById('authStep2FA').style.display = 'block';
      setAuthMsg('Conta protegida com 2FA. Digite sua senha.');
    } else {
      await onLoggedIn();
    }
  } catch (e) {
    setAuthMsg(e.message, true);
  }
}

async function verify2FA() {
  const password = document.getElementById('lPass').value;
  setAuthMsg('Desbloqueando 2FA...');
  try {
    await api('/api/auth/verify_2fa', {
      method: 'POST',
      body: JSON.stringify({ password }),
    });
    await onLoggedIn();
  } catch (e) {
    setAuthMsg(e.message, true);
  }
}

async function logoutAccount() {
  try {
    await api('/api/auth/logout', { method: 'POST' });
    dialogs = [];
    origInfo = null;
    destInfo = null;
    resetAuthUI();
    toast('Desconectado da sessão.');
  } catch (e) {}
}

async function onLoggedIn() {
  document.getElementById('loginGate').style.display = 'none';
  document.getElementById('mainApp').style.display = 'block';
  await loadDialogs(false);
}

// ── CANAIS & TÓPICOS ──────────────────────────────────────────────────────────

async function loadDialogs(force = false) {
  document.getElementById('origChatList').innerHTML =
    '<div style="padding:12px;color:var(--muted);font-size:0.83rem;">Carregando canais e grupos...</div>';
  document.getElementById('destChatList').innerHTML =
    '<div style="padding:12px;color:var(--muted);font-size:0.83rem;">Carregando canais e grupos...</div>';
  try {
    const res = await api(`/api/dialogs?force=${force ? 'true' : 'false'}`);
    dialogs = res.dialogs || [];
    document.getElementById('dialogsCount').textContent = `${dialogs.length} canais/grupos`;
    renderChatList('orig');
    renderChatList('dest');
  } catch (e) {}
}

function renderChatList(side) {
  const q = (document.getElementById(side + 'Search').value || '').toLowerCase().trim();
  const listEl = document.getElementById(side + 'ChatList');
  const filtered = dialogs.filter(d =>
    !q ||
    d.title.toLowerCase().includes(q) ||
    d.id.includes(q) ||
    (d.username || '').toLowerCase().includes(q)
  );
  if (!filtered.length) {
    listEl.innerHTML =
      '<div style="padding:12px;color:var(--muted);font-size:0.83rem;">Nenhum canal/grupo encontrado.</div>';
    return;
  }
  const curId = side === 'orig' ? (origInfo && origInfo.id) : (destInfo && destInfo.id);
  listEl.innerHTML = filtered.map(d => {
    const tagClass = d.is_forum ? '' : (d.kind === 'Canal' ? 'canal' : 'grupo');
    return `
      <div class="chat-item ${curId === d.id ? 'active' : ''}" onclick="selectChat('${side}', '${escapeHtml(d.id)}')">
        <div style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
          <strong>${escapeHtml(d.title)}</strong>
          <span class="chat-item-id">${escapeHtml(d.id)}</span>
        </div>
        <span class="kind-tag ${tagClass}">${escapeHtml(d.kind)}</span>
      </div>
    `;
  }).join('');
}

function toggleManual(side) {
  const el = document.getElementById(side + 'ManualBox');
  el.style.display = el.style.display === 'flex' ? 'none' : 'flex';
}

async function selectManual(side) {
  const val = document.getElementById(side + 'ManualInput').value.trim();
  if (!val) return toast('Cole um link ou ID primeiro.');
  await selectChat(side, val);
}

function clearSelection(side) {
  if (side === 'orig') {
    origInfo = null;
    selectedOrigTopicIds.clear();
    customMapState = {};
    document.getElementById('origSelectedBox').style.display = 'none';
    document.getElementById('origTopicsBox').style.display = 'none';
    document.getElementById('origSearchWrap').style.display = 'block';
  } else {
    destInfo = null;
    document.getElementById('destSelectedBox').style.display = 'none';
    document.getElementById('destRoutingBox').style.display = 'none';
    document.getElementById('destSearchWrap').style.display = 'block';
  }
  renderChatList(side);
}

async function selectChat(side, ref) {
  toast('Carregando detalhes e tópicos...');
  try {
    const info = await api('/api/chats/inspect', {
      method: 'POST',
      body: JSON.stringify({ ref: String(ref) }),
    });

    if (side === 'orig') {
      origInfo = info;
      document.getElementById('origSelTitle').textContent = info.title;
      document.getElementById('origSelKind').textContent = info.kind;
      document.getElementById('origSelectedBox').style.display = 'flex';
      document.getElementById('origSearchWrap').style.display = 'none';
      document.getElementById('origManualBox').style.display = 'none';
      document.getElementById('origTopicSearch').value = '';

      selectedOrigTopicIds = new Set((info.topics || []).map(t => t.id));
      customMapState = {};
      if (info.is_forum && info.topics.length) {
        document.getElementById('origTopicsBox').style.display = 'block';
        renderOriginTopics();
      } else {
        document.getElementById('origTopicsBox').style.display = 'none';
      }
    } else {
      destInfo = info;
      document.getElementById('destSelTitle').textContent = info.title;
      document.getElementById('destSelKind').textContent = info.kind;
      document.getElementById('destSelectedBox').style.display = 'flex';
      document.getElementById('destSearchWrap').style.display = 'none';
      document.getElementById('destManualBox').style.display = 'none';

      if (info.is_forum) {
        document.getElementById('destRoutingBox').style.display = 'block';
        populateDestSingleSelect();
      } else {
        document.getElementById('destRoutingBox').style.display = 'none';
      }
    }
    renderDestRouting();
  } catch (e) {}
}

function renderOriginTopics() {
  if (!origInfo || !origInfo.topics) return;
  const grid = document.getElementById('origTopicsGrid');
  const q = (document.getElementById('origTopicSearch').value || '').toLowerCase().trim();
  document.getElementById('origTopicsCount').textContent =
    `${selectedOrigTopicIds.size}/${origInfo.topics.length}`;
  const filtered = origInfo.topics.filter(t =>
    !q || t.title.toLowerCase().includes(q) || String(t.id).includes(q)
  );
  grid.innerHTML = filtered.map(t => {
    const isChecked = selectedOrigTopicIds.has(t.id);
    return `
      <label class="topic-chip ${isChecked ? 'checked' : ''}">
        <input type="checkbox" ${isChecked ? 'checked' : ''} onchange="toggleOriginTopic(${t.id}, this.checked)" />
        <span>${escapeHtml(t.title)} <span style="opacity:0.55">#${t.id}</span></span>
      </label>
    `;
  }).join('');
}

function toggleOriginTopic(id, checked) {
  if (checked) selectedOrigTopicIds.add(id);
  else selectedOrigTopicIds.delete(id);
  renderOriginTopics();
  renderDestRouting();
}

function selectAllOriginTopics(all) {
  if (!origInfo) return;
  if (all) selectedOrigTopicIds = new Set(origInfo.topics.map(t => t.id));
  else selectedOrigTopicIds.clear();
  renderOriginTopics();
  renderDestRouting();
}

function populateDestSingleSelect() {
  const sel = document.getElementById('destSingleTopicSelect');
  const topics = (destInfo && destInfo.topics) || [];
  sel.innerHTML =
    `<option value="new">➕ Criar novo tópico no destino...</option>` +
    topics.map(t => `<option value="${t.id}">📌 ${escapeHtml(t.title)} (#${t.id})</option>`).join('');
  if (topics.length) sel.value = String(topics[0].id);
  toggleNewSingleInput();
}

function toggleNewSingleInput() {
  const v = document.getElementById('destSingleTopicSelect').value;
  document.getElementById('destSingleNewName').style.display = v === 'new' ? 'block' : 'none';
}

function renderDestRouting() {
  if (!destInfo || !destInfo.is_forum) return;
  const mode = document.getElementById('destModeSelect').value;
  document.getElementById('destSinglePanel').style.display = mode === 'single' ? 'block' : 'none';
  document.getElementById('destCustomPanel').style.display = mode === 'custom' ? 'block' : 'none';

  if (mode === 'custom') {
    const rows = document.getElementById('destCustomRows');
    const destTopics = destInfo.topics || [];
    const srcTopics = (origInfo && origInfo.is_forum)
      ? origInfo.topics.filter(t => selectedOrigTopicIds.has(t.id))
      : [{ id: '__all__', title: (origInfo ? origInfo.title : 'Origem completa') }];

    if (!srcTopics.length) {
      rows.innerHTML =
        '<div style="color:var(--warn);font-size:0.8rem;padding:8px;">Selecione ao menos 1 tópico na origem.</div>';
      return;
    }

    const optsHtml = (curVal) => {
      let h = `<option value="mirror" ${curVal === 'mirror' ? 'selected' : ''}>✨ Espelhar / Criar igual</option>`;
      h += `<option value="new_custom" ${curVal.startsWith('new::') ? 'selected' : ''}>➕ Novo tópico com nome personalizado...</option>`;
      for (const dt of destTopics) {
        h += `<option value="${dt.id}" ${curVal === String(dt.id) ? 'selected' : ''}>📌 ${escapeHtml(dt.title)} (#${dt.id})</option>`;
      }
      return h;
    };

    rows.innerHTML = srcTopics.map(st => {
      const key = String(st.id);
      const cur = customMapState[key] || 'mirror';
      const isNew = cur.startsWith('new::');
      const customName = isNew ? cur.slice(5) : '';
      return `
        <div class="map-row">
          <div style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escapeHtml(st.title)}">
            <strong>${escapeHtml(st.title)}</strong>
          </div>
          <div style="text-align:center;color:var(--accent);font-weight:700;">→</div>
          <div>
            <select onchange="onCustomMapSelect('${key}', this.value)">${optsHtml(cur)}</select>
            <input type="text" placeholder="Nome do novo tópico..." value="${escapeHtml(customName)}"
              style="display:${isNew ? 'block' : 'none'};margin-top:5px;padding:7px 9px;font-size:0.8rem;"
              oninput="customMapState['${key}'] = 'new::' + this.value" />
          </div>
        </div>
      `;
    }).join('');
  }
}

function onCustomMapSelect(key, val) {
  if (val === 'new_custom') {
    customMapState[key] = 'new::';
  } else {
    customMapState[key] = val;
  }
  renderDestRouting();
}

// ── ENFILEIRAR / CLONAR ───────────────────────────────────────────────────────

async function enqueueJob(startNow) {
  if (!origInfo || !destInfo) return toast('Selecione Origem e Destino primeiro.');
  if (origInfo.is_forum && selectedOrigTopicIds.size === 0) {
    return toast('Selecione pelo menos 1 tópico na origem (ou clique em Selecionar Todos).');
  }

  const destMode = destInfo.is_forum ? document.getElementById('destModeSelect').value : 'mirror';
  let destSingleTarget = null;
  if (destInfo.is_forum && destMode === 'single') {
    const selVal = document.getElementById('destSingleTopicSelect').value;
    if (selVal === 'new') {
      const nm = document.getElementById('destSingleNewName').value.trim();
      if (!nm) return toast('Digite o nome do novo tópico de destino.');
      destSingleTarget = 'new::' + nm;
    } else {
      destSingleTarget = selVal;
    }
  }

  const selTopicsArr = (origInfo.is_forum && selectedOrigTopicIds.size < origInfo.topics.length)
    ? Array.from(selectedOrigTopicIds)
    : [];

  await api('/api/queue/add', {
    method: 'POST',
    body: JSON.stringify({
      origin: origInfo.id,
      origin_title: origInfo.title,
      destination: destInfo.id,
      destination_title: destInfo.title,
      selected_origin_topics: selTopicsArr,
      dest_mode: destMode,
      dest_single_target: destSingleTarget,
      custom_topic_map: destMode === 'custom' ? customMapState : {},
      speed_profile: document.getElementById('fSpeed').value,
      copy_profile: document.getElementById('cProfile').checked,
      copy_icons: document.getElementById('cIcons').checked,
      clean_hashtags: document.getElementById('cHash').checked,
      drop_author: document.getElementById('cDrop').checked,
      only_media: document.getElementById('cMedia').checked,
    }),
  });

  toast(startNow ? '🚀 Operação iniciada!' : '➕ Adicionada à fila! Você já pode montar o próximo clone.');
  if (startNow) {
    await api('/api/queue/start', { method: 'POST' });
  } else {
    clearSelection('orig');
    clearSelection('dest');
  }
}

async function startQueue() { await api('/api/queue/start', { method: 'POST' }); }
async function pauseQueue() { await api('/api/queue/pause', { method: 'POST' }); }
async function stopQueue() { await api('/api/queue/stop', { method: 'POST' }); }
async function moveJob(id, dir) { await api(`/api/queue/${id}/move/${dir}`, { method: 'POST' }); }
async function jobAction(id, act) { await api(`/api/queue/${id}/action/${act}`, { method: 'POST' }); }
async function deleteJob(id) { await api(`/api/queue/${id}`, { method: 'DELETE' }); }

function uploadBg(ev) {
  const file = ev.target.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = async () => {
    await api('/api/bg', { method: 'POST', body: JSON.stringify({ data_url: reader.result }) });
    location.reload();
  };
  reader.readAsDataURL(file);
}

// ── ESTADO & WEBSOCKET ────────────────────────────────────────────────────────

function appendLog(entry) {
  const box = document.getElementById('logBox');
  const div = document.createElement('div');
  div.className = `l-${entry.level || 'info'}`;
  div.innerHTML = `<span class="log-ts">[${entry.ts}]</span>${escapeHtml(entry.msg)}`;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

function renderState(s) {
  state = s;

  if (!document.getElementById('lApiId').value && s.config) {
    document.getElementById('lApiId').value = s.config.api_id || '';
    document.getElementById('lApiHash').value = s.config.api_hash || '';
    document.getElementById('lSession').value = s.config.session_name || 'minha_sessao';
  }
  document.getElementById('sessionsDatalist').innerHTML =
    (s.sessions || []).map(nm => `<option value="${escapeHtml(nm)}"></option>`).join('');

  const gate = document.getElementById('loginGate');
  const main = document.getElementById('mainApp');
  if (s.authenticated) {
    const wasHidden = main.style.display === 'none';
    gate.style.display = 'none';
    main.style.display = 'block';
    document.getElementById('userPill').textContent = s.user ? s.user.name : 'Conectado';
    if (wasHidden && !dialogs.length) loadDialogs(false);
  } else {
    gate.style.display = 'flex';
    main.style.display = 'none';
  }

  document.getElementById('dotShield').className =
    'dot ' + (s.floodwait_left > 0 ? 'warn' : (s.running ? 'on' : ''));
  document.getElementById('shieldText').textContent = s.shield_status;
  document.getElementById('btnPause').textContent = s.paused ? '▶ Retomar' : '⏸ Pausar';

  const q = s.queue || [];
  const queued = q.filter(j => j.status === 'queued' || j.status === 'paused').length;
  const done = q.filter(j => j.status === 'completed').length;
  document.getElementById('mQueue').textContent = q.length;
  document.getElementById('mQueueSub').textContent = `${queued} aguardando • ${done} concluído(s)`;
  document.getElementById('queueCounter').textContent = `${q.length} operação(ões)`;

  const active = q.find(j => j.id === s.active_job_id) || q.find(j => j.status === 'running');
  if (active) {
    const p = active.progress || {};
    document.getElementById('mSpeed').innerHTML =
      `${p.speed_mpm || 0} <span style="font-size:0.82rem;color:var(--muted)">msg/min</span>`;
    document.getElementById('mEta').textContent = `ETA: ${p.eta || '--'}`;
    document.getElementById('mDone').textContent = `${p.done || 0} / ${p.total || 0}`;
    document.getElementById('mTopic').textContent = p.current_topic || active.name;
  } else {
    document.getElementById('mSpeed').innerHTML =
      `0 <span style="font-size:0.82rem;color:var(--muted)">msg/min</span>`;
    document.getElementById('mEta').textContent = `ETA: --`;
    document.getElementById('mDone').textContent = '—';
    document.getElementById('mTopic').textContent = s.running ? 'Preparando próximo...' : 'Em espera';
  }

  const list = document.getElementById('queueList');
  if (!q.length) {
    list.innerHTML =
      '<div style="color:var(--muted);font-size:0.85rem;padding:26px;text-align:center;">Selecione Origem e Destino à esquerda para iniciar um clone ou montar uma fila em sequência.</div>';
    return;
  }

  const labels = {
    queued: 'NA FILA',
    running: 'CLONANDO',
    completed: 'CONCLUÍDO',
    paused: 'PAUSADO',
    error: 'ERRO',
    cancelled: 'CANCELADO',
  };

  list.innerHTML = q.map((j, i) => {
    const p = j.progress || {};
    const pct = p.total > 0
      ? Math.min(100, Math.round((p.done / p.total) * 100))
      : (j.status === 'completed' ? 100 : 0);
    const profName = (s.profiles && s.profiles[j.speed_profile])
      ? s.profiles[j.speed_profile].label
      : j.speed_profile;
    const errHtml = j.last_error
      ? `<div style="color:#f87171;font-size:0.76rem;margin-top:4px;">⚠ ${escapeHtml(j.last_error)}</div>`
      : '';
    return `
      <div class="job-card ${j.status === 'running' ? 'running' : ''}">
        <div class="job-top">
          <div>
            <div class="job-name">#${i + 1} · ${escapeHtml(j.name)}</div>
            <div class="job-meta">${escapeHtml(j.route_summary || '')} • ${escapeHtml(profName)} ${j.restricted_mode ? '• 🔒 Modo Desbloqueio' : ''}</div>
          </div>
          <span class="badge b-${j.status}">${labels[j.status] || j.status}</span>
        </div>
        ${errHtml}
        <div class="bar-wrap"><div class="bar-fill" style="width:${pct}%"></div></div>
        <div class="job-foot">
          <span>${pct}% (${p.done || 0}/${p.total || 0}) • ⚡ ${p.speed_mpm || 0} m/m • Erros: ${p.errors || 0}</span>
          <div class="job-actions">
            <button class="btn btn-sm" onclick="moveJob('${j.id}','up')" title="Subir">↑</button>
            <button class="btn btn-sm" onclick="moveJob('${j.id}','down')" title="Descer">↓</button>
            ${j.status !== 'running'
              ? `<button class="btn btn-sm" onclick="jobAction('${j.id}','requeue')" title="Recolocar na fila">↻</button>`
              : `<button class="btn btn-danger btn-sm" onclick="jobAction('${j.id}','cancel')" title="Cancelar">✕</button>`}
            ${p.errors > 0
              ? `<button class="btn btn-warn btn-sm" onclick="jobAction('${j.id}','reprocess_errors')" title="Reprocessar erros">🔁</button>`
              : ''}
            <button class="btn btn-sm" onclick="jobAction('${j.id}','fix_icons')" title="Corrigir ícones">🎨</button>
            <button class="btn btn-sm" onclick="jobAction('${j.id}','reset')" title="Resetar checkpoint">🧹</button>
            ${j.status !== 'running'
              ? `<button class="btn btn-danger btn-sm" onclick="deleteJob('${j.id}')" title="Remover">🗑</button>`
              : ''}
          </div>
        </div>
      </div>
    `;
  }).join('');
}

function connectWS() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  ws = new WebSocket(`${proto}://${location.host}/ws/logs`);
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === 'init') {
      renderState(msg.state);
      document.getElementById('logBox').innerHTML = '';
      (msg.logs || []).forEach(appendLog);
    } else if (msg.type === 'state') {
      renderState(msg.state || msg.data);
    } else if (msg.type === 'log') {
      appendLog(msg.data);
    }
  };
  ws.onclose = () => setTimeout(connectWS, 2000);
}

connectWS();

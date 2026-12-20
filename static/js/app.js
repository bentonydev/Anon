let state = null;
let dialogs = [];
let communities = [];
let origInfo = null;
let destInfo = null;
let origCommunity = null;
let destCommunity = null;
let selectedOrigTopicIds = new Set();
let customMapState = {};
let pendingEnqueue = null;
let selectedModalCommunityId = null;
let loadingDialogs = false;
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
      setAuthMsg('Autenticado! Iniciando aquecimento da conta...');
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
    communities = [];
    origInfo = null;
    destInfo = null;
    origCommunity = null;
    destCommunity = null;
    resetAuthUI();
    toast('Desconectado da sessão.');
  } catch (e) {}
}

async function onLoggedIn() {
  document.getElementById('loginGate').style.display = 'none';
  document.getElementById('mainApp').style.display = 'block';
  if (state && state.warmed_up) {
    await loadDialogs(false);
  } else {
    const warmMsg = '<div style="padding:12px;color:#fcd34d;font-size:0.83rem;">🔥 Aquecendo conta antes de carregar os canais...</div>';
    document.getElementById('origChatList').innerHTML = warmMsg;
    document.getElementById('destChatList').innerHTML = warmMsg;
  }
}

// ── CANAIS & TÓPICOS ──────────────────────────────────────────────────────────

function kindTagClass(item) {
  if (item.is_community || item.kind === 'Comunidade') return 'comunidade';
  if (item.is_forum || item.kind === 'Fórum') return '';
  if (item.kind === 'Supergrupo' || item.is_megagroup) return 'supergrupo';
  if (item.kind === 'Canal' || item.is_broadcast) return 'canal';
  return 'grupo';
}

async function loadDialogs(force = false) {
  if (loadingDialogs) return;
  loadingDialogs = true;
  const msg = (state && state.warming_up)
    ? '<div style="padding:12px;color:#fcd34d;font-size:0.83rem;">🔥 Aguardando aquecimento da conta finalizar para carregar canais...</div>'
    : '<div style="padding:12px;color:var(--muted);font-size:0.83rem;">Carregando canais, supergrupos e comunidades...</div>';
  document.getElementById('origChatList').innerHTML = msg;
  document.getElementById('destChatList').innerHTML = msg;
  try {
    const res = await api(`/api/dialogs?force=${force ? 'true' : 'false'}`);
    dialogs = res.dialogs || [];
    communities = res.communities || dialogs.filter(d => d.is_community);
    document.getElementById('dialogsCount').textContent =
      `${dialogs.length} chats (${communities.length} comunidades)`;
    renderChatList('orig');
    renderChatList('dest');
  } catch (e) {
  } finally {
    loadingDialogs = false;
  }
}

function renderChatList(side) {
  const q = (document.getElementById(side + 'Search').value || '').toLowerCase().trim();
  const listEl = document.getElementById(side + 'ChatList');
  const filtered = dialogs.filter(d =>
    !q ||
    d.title.toLowerCase().includes(q) ||
    d.id.includes(q) ||
    (d.kind || '').toLowerCase().includes(q) ||
    (d.username || '').toLowerCase().includes(q)
  );
  if (!filtered.length) {
    listEl.innerHTML =
      '<div style="padding:12px;color:var(--muted);font-size:0.83rem;">Nenhum canal, supergrupo ou comunidade encontrado.</div>';
    return;
  }
  const curId = side === 'orig' ? (origInfo && origInfo.id) : (destInfo && destInfo.id);
  listEl.innerHTML = filtered.map(d => {
    const tagClass = kindTagClass(d);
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

function renderCommunityList(side) {
  const comm = side === 'orig' ? origCommunity : destCommunity;
  const listEl = document.getElementById(side + 'CommunityList');
  if (!comm) return;
  const q = (document.getElementById(side + 'CommunitySearch').value || '').toLowerCase().trim();
  const all = comm.community_chats || [];
  const filtered = all.filter(c =>
    !q ||
    c.title.toLowerCase().includes(q) ||
    c.id.includes(q) ||
    (c.kind || '').toLowerCase().includes(q)
  );
  if (!filtered.length) {
    listEl.innerHTML =
      '<div style="padding:12px;color:var(--muted);font-size:0.83rem;">Nenhum canal/supergrupo encontrado nesta comunidade.</div>';
    return;
  }
  listEl.innerHTML = filtered.map(c => {
    const tagClass = kindTagClass(c);
    const visTag = c.visible
      ? ''
      : '<span class="kind-tag hidden-tag" style="margin-left:4px;">Oculto</span>';
    const joinTag = c.joined
      ? ''
      : '<span class="kind-tag join-tag" style="margin-left:4px;">Entrar e Selecionar</span>';
    return `
      <div class="chat-item" onclick="selectChat('${side}', '${escapeHtml(c.id)}', true)">
        <div style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
          <strong>${escapeHtml(c.title)}</strong>
          <span class="chat-item-id">${escapeHtml(c.id)}</span>
        </div>
        <div style="display:flex;align-items:center;flex-shrink:0;">
          <span class="kind-tag ${tagClass}">${escapeHtml(c.kind)}</span>
          ${visTag}
          ${joinTag}
        </div>
      </div>
    `;
  }).join('');
}

function closeCommunityView(side) {
  if (side === 'orig') {
    origCommunity = null;
  } else {
    destCommunity = null;
  }
  document.getElementById(side + 'CommunityBox').style.display = 'none';
  document.getElementById(side + 'SearchWrap').style.display = 'block';
  renderChatList(side);
}

function toggleManual(side) {
  const el = document.getElementById(side + 'ManualBox');
  const opening = el.style.display !== 'flex';
  el.style.display = opening ? 'flex' : 'none';
  if (side === 'dest' && opening) {
    document.getElementById('destCreateBox').style.display = 'none';
  }
}

function toggleCreateDest(forceState) {
  const box = document.getElementById('destCreateBox');
  const shouldOpen = typeof forceState === 'boolean' ? forceState : box.style.display === 'none';
  box.style.display = shouldOpen ? 'block' : 'none';
  if (shouldOpen) {
    document.getElementById('destManualBox').style.display = 'none';
    const titleInput = document.getElementById('destCreateTitle');
    if (origInfo && origInfo.title) {
      titleInput.placeholder = `Ex: ${origInfo.title}`;
    }
    titleInput.focus();
  }
}

function copyOriginNameToCreate() {
  if (!origInfo || !origInfo.title) {
    return toast('Selecione um canal ou grupo de Origem primeiro.');
  }
  document.getElementById('destCreateTitle').value = origInfo.title;
  toast('📋 Nome da origem copiado!');
}

async function createDestinationChat() {
  const titleEl = document.getElementById('destCreateTitle');
  const aboutEl = document.getElementById('destCreateAbout');
  const kindEl = document.getElementById('destCreateKind');
  const btn = document.getElementById('btnCreateDest');

  const title = titleEl.value.trim();
  if (!title) {
    titleEl.focus();
    return toast('Digite um nome para o novo canal ou grupo.');
  }

  const prevText = btn.textContent;
  btn.disabled = true;
  btn.textContent = '⏳ Criando no Telegram...';
  try {
    const info = await api('/api/chats/create', {
      method: 'POST',
      body: JSON.stringify({
        title,
        kind: kindEl.value,
        about: aboutEl.value.trim(),
      }),
    });

    const dialogItem = {
      id: info.id,
      title: info.title,
      kind: info.kind,
      is_community: false,
      is_forum: info.is_forum,
      is_megagroup: info.is_megagroup,
      is_broadcast: info.is_broadcast,
      username: '',
      participants: 1,
      joined: true,
    };
    dialogs = [dialogItem, ...dialogs.filter(d => d.id !== info.id)];
    document.getElementById('dialogsCount').textContent =
      `${dialogs.length} chats (${communities.length} comunidades)`;
    renderChatList('orig');
    renderChatList('dest');

    applySelectedChat('dest', info);
    titleEl.value = '';
    aboutEl.value = '';
    toggleCreateDest(false);
    toast(`✅ ${info.kind} "${info.title}" criado e selecionado como destino!`);
  } catch (e) {
  } finally {
    btn.disabled = false;
    btn.textContent = prevText;
  }
}

async function selectManual(side) {
  const val = document.getElementById(side + 'ManualInput').value.trim();
  if (!val) return toast('Cole um link, @usuario ou ID primeiro.');
  await selectChat(side, val, true);
}

function clearSelection(side) {
  if (side === 'orig') {
    origInfo = null;
    origCommunity = null;
    selectedOrigTopicIds.clear();
    customMapState = {};
    document.getElementById('origSelectedBox').style.display = 'none';
    document.getElementById('origLinkedChatBox').style.display = 'none';
    document.getElementById('origCommunityBox').style.display = 'none';
    document.getElementById('origTopicsBox').style.display = 'none';
    document.getElementById('origSearchWrap').style.display = 'block';
  } else {
    destInfo = null;
    destCommunity = null;
    document.getElementById('destSelectedBox').style.display = 'none';
    document.getElementById('destLinkedChatBox').style.display = 'none';
    document.getElementById('destCommunityBox').style.display = 'none';
    document.getElementById('destRoutingBox').style.display = 'none';
    document.getElementById('destSearchWrap').style.display = 'block';
  }
  renderChatList(side);
}

function renderLinkedChatBar(side, info) {
  const bar = document.getElementById(side + 'LinkedChatBox');
  if (!bar) return;
  if (info && info.linked_chat) {
    const lc = info.linked_chat;
    bar.innerHTML = `
      <span>🔗 ${escapeHtml(lc.kind)} vinculado: <strong>${escapeHtml(lc.title)}</strong></span>
      <button class="btn btn-sm" onclick="selectChat('${side}', '${escapeHtml(lc.id)}', true)">Abrir ${escapeHtml(lc.kind)}</button>
    `;
    bar.style.display = 'flex';
  } else {
    bar.style.display = 'none';
    bar.innerHTML = '';
  }
}

function applySelectedChat(side, info) {
  // Se o item selecionado for uma Comunidade, abre a lista de canais/supergrupos dela
  if (info.is_community) {
    if (side === 'orig') {
      origCommunity = info;
      origInfo = null;
      document.getElementById('origSelectedBox').style.display = 'none';
      document.getElementById('origTopicsBox').style.display = 'none';
      document.getElementById('origLinkedChatBox').style.display = 'none';
      document.getElementById('origSearchWrap').style.display = 'none';
      document.getElementById('origManualBox').style.display = 'none';
      document.getElementById('origCommunityTitle').textContent = info.title;
      document.getElementById('origCommunityCount').textContent =
        `${(info.community_chats || []).length} canal(is)/supergrupo(s)`;
      document.getElementById('origCommunitySearch').value = '';
      document.getElementById('origCommunityBox').style.display = 'block';
      renderCommunityList('orig');
    } else {
      destCommunity = info;
      destInfo = null;
      document.getElementById('destSelectedBox').style.display = 'none';
      document.getElementById('destRoutingBox').style.display = 'none';
      document.getElementById('destLinkedChatBox').style.display = 'none';
      document.getElementById('destSearchWrap').style.display = 'none';
      document.getElementById('destManualBox').style.display = 'none';
      document.getElementById('destCreateBox').style.display = 'none';
      document.getElementById('destCommunityTitle').textContent = info.title;
      document.getElementById('destCommunityCount').textContent =
        `${(info.community_chats || []).length} canal(is)/supergrupo(s)`;
      document.getElementById('destCommunitySearch').value = '';
      document.getElementById('destCommunityBox').style.display = 'block';
      renderCommunityList('dest');
    }
    toast(`Comunidade "${info.title}" aberta — escolha um canal ou supergrupo.`);
    return;
  }

  if (side === 'orig') {
    origInfo = info;
    document.getElementById('origSelTitle').textContent = info.title;
    document.getElementById('origSelKind').textContent = info.kind;
    document.getElementById('origSelKind').className = 'kind-tag ' + kindTagClass(info);
    document.getElementById('origSelectedBox').style.display = 'flex';
    document.getElementById('origSearchWrap').style.display = 'none';
    document.getElementById('origManualBox').style.display = 'none';
    document.getElementById('origCommunityBox').style.display = 'none';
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
    document.getElementById('destSelKind').className = 'kind-tag ' + kindTagClass(info);
    document.getElementById('destSelectedBox').style.display = 'flex';
    document.getElementById('destSearchWrap').style.display = 'none';
    document.getElementById('destManualBox').style.display = 'none';
    document.getElementById('destCreateBox').style.display = 'none';
    document.getElementById('destCommunityBox').style.display = 'none';

    if (info.is_forum) {
      document.getElementById('destRoutingBox').style.display = 'block';
      populateDestSingleSelect();
    } else {
      document.getElementById('destRoutingBox').style.display = 'none';
    }
  }
  renderLinkedChatBar(side, info);
  renderDestRouting();
}

async function selectChat(side, ref, autoJoin = true) {
  toast('Carregando detalhes (entrando se necessário)...');
  try {
    const info = await api('/api/chats/inspect', {
      method: 'POST',
      body: JSON.stringify({ ref: String(ref), auto_join: Boolean(autoJoin) }),
    });
    if (!info.is_community && !dialogs.some(d => d.id === info.id)) {
      dialogs = [info, ...dialogs];
      document.getElementById('dialogsCount').textContent =
        `${dialogs.length} chats (${communities.length} comunidades)`;
      renderChatList('orig');
      renderChatList('dest');
    }
    applySelectedChat(side, info);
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
      let h = `<option value="mirror" ${curVal === 'mirror' ? 'selected' : ''}>Espelhar / Criar igual</option>`;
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

// ── ENFILEIRAR / CLONAR + MODAL DE COMUNIDADE ─────────────────────────────────

function openCommunityModal(startNow) {
  selectedModalCommunityId = null;
  document.getElementById('commModalSearch').value = '';
  document.getElementById('commModalVis').value = 'visible';

  const actionTxt = startNow ? 'iniciar a clonagem' : 'adicionar à fila';
  document.getElementById('commModalDestInfo').innerHTML =
    `Destino: <strong>${escapeHtml(destInfo.title)}</strong> (${escapeHtml(destInfo.kind)}) — ` +
    `escolha uma comunidade abaixo (opcional) ou siga direto para ${actionTxt}.`;

  document.getElementById('btnCommModalSkip').textContent =
    startNow ? 'Não conectar (Clonar Agora)' : 'Não conectar (Adicionar à Fila)';
  document.getElementById('btnCommModalConnect').textContent =
    startNow ? '🔗 Conectar e Clonar Agora' : '🔗 Conectar e Adicionar à Fila';

  renderCommunityModalList();
  document.getElementById('communityLinkModal').classList.add('open');
}

function closeCommunityModal() {
  document.getElementById('communityLinkModal').classList.remove('open');
  pendingEnqueue = null;
  selectedModalCommunityId = null;
}

function selectModalCommunity(commId) {
  selectedModalCommunityId = selectedModalCommunityId === commId ? null : commId;
  renderCommunityModalList();
}

function renderCommunityModalList() {
  const listEl = document.getElementById('commModalList');
  const q = (document.getElementById('commModalSearch').value || '').toLowerCase().trim();
  const filtered = communities.filter(c =>
    !q || c.title.toLowerCase().includes(q) || c.id.includes(q)
  );

  const btnConnect = document.getElementById('btnCommModalConnect');
  btnConnect.disabled = !selectedModalCommunityId;

  if (!filtered.length) {
    listEl.innerHTML =
      '<div style="padding:14px;color:var(--muted);font-size:0.82rem;text-align:center;">' +
      (communities.length
        ? 'Nenhuma comunidade corresponde ao filtro.'
        : 'Nenhuma comunidade encontrada na conta. Clique em "Não conectar" para seguir direto.') +
      '</div>';
    return;
  }

  listEl.innerHTML = filtered.map(c => {
    const isSel = selectedModalCommunityId === c.id;
    const roleTag = c.can_manage
      ? '<span class="kind-tag comunidade">Comunidade</span>'
      : '<span class="kind-tag hidden-tag">Sem admin</span>';
    return `
      <div class="chat-item ${isSel ? 'active' : ''}" onclick="selectModalCommunity('${escapeHtml(c.id)}')">
        <div style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
          <strong>${isSel ? '✓ ' : ''}${escapeHtml(c.title)}</strong>
          <span class="chat-item-id">${escapeHtml(c.id)}</span>
        </div>
        ${roleTag}
      </div>
    `;
  }).join('');
}

async function refreshModalCommunities() {
  const btn = document.getElementById('btnRefreshModalComms');
  btn.disabled = true;
  btn.textContent = '⏳ Atualizando...';
  try {
    await loadDialogs(true);
    renderCommunityModalList();
  } finally {
    btn.disabled = false;
    btn.textContent = '🔄 Atualizar';
  }
}

async function confirmCommunityModal(shouldLink) {
  if (!pendingEnqueue) return closeCommunityModal();

  const btnSkip = document.getElementById('btnCommModalSkip');
  const btnConnect = document.getElementById('btnCommModalConnect');
  const prevConnectTxt = btnConnect.textContent;
  btnSkip.disabled = true;
  btnConnect.disabled = true;

  try {
    const jobData = pendingEnqueue;
    if (shouldLink && selectedModalCommunityId) {
      btnConnect.textContent = '⏳ Conectando à comunidade...';
      const vis = document.getElementById('commModalVis').value || 'visible';
      const linkRes = await api('/api/chats/link_community', {
        method: 'POST',
        body: JSON.stringify({
          community_id: selectedModalCommunityId,
          target_id: jobData.payload.destination,
          visibility: vis,
        }),
      });
      const visLabel = linkRes.visibility === 'hidden' ? 'Oculto' : 'Visível';
      jobData.payload.community_note = `Comunidade: ${linkRes.community.title} (${visLabel})`;
      toast(`✅ Conectado à comunidade "${linkRes.community.title}" (${visLabel})!`);
    }

    await api('/api/queue/add', {
      method: 'POST',
      body: JSON.stringify(jobData.payload),
    });

    const startNow = jobData.startNow;
    closeCommunityModal();

    toast(startNow ? '🚀 Operação iniciada!' : '➕ Adicionada à fila! Você já pode montar o próximo clone.');
    if (startNow) {
      await api('/api/queue/start', { method: 'POST' });
    } else {
      clearSelection('orig');
      clearSelection('dest');
    }
  } catch (e) {
  } finally {
    btnSkip.disabled = false;
    btnConnect.textContent = prevConnectTxt;
    btnConnect.disabled = !selectedModalCommunityId;
  }
}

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

  pendingEnqueue = {
    startNow: Boolean(startNow),
    payload: {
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
      pin_first_message: document.getElementById('cPinFirst').checked,
      community_note: '',
    },
  };

  openCommunityModal(Boolean(startNow));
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
    gate.style.display = 'none';
    main.style.display = 'block';
    document.getElementById('userPill').textContent = s.user ? s.user.name : 'Conectado';
    if (s.warming_up && !dialogs.length && !loadingDialogs) {
      const warmMsg = '<div style="padding:12px;color:#fcd34d;font-size:0.83rem;">🔥 Aquecendo conta antes de carregar os canais...</div>';
      document.getElementById('origChatList').innerHTML = warmMsg;
      document.getElementById('destChatList').innerHTML = warmMsg;
    } else if (s.warmed_up && !dialogs.length && !loadingDialogs) {
      loadDialogs(false);
    }
  } else {
    gate.style.display = 'flex';
    main.style.display = 'none';
  }

  document.getElementById('dotShield').className =
    'dot ' + ((s.floodwait_left > 0 || s.warming_up) ? 'warn' : ((s.running || s.warmed_up) ? 'on' : ''));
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
    document.getElementById('mTopic').textContent = s.warming_up
      ? '🔥 Aquecendo conta...'
      : (s.running ? 'Preparando próximo...' : 'Em espera');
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

(() => {
  const socket = io({
    transports: ["polling", "websocket"],
    reconnection: true,
    reconnectionAttempts: Infinity,
    reconnectionDelay: 1000,
    reconnectionDelayMax: 5000,
  });

  let metaData = null;
  let state = null;
  let selectedAvatar = localStorage.getItem("coup_avatar") || "🕶️";
  let myToken = localStorage.getItem("coup_token") || null;
  let savedRoom = localStorage.getItem("coup_room") || null;
  let pendingUrlSala = (new URLSearchParams(window.location.search).get("sala") || "").trim().toUpperCase() || null;
  let reconnectPending = false;
  let soundEnabled = localStorage.getItem("coup_sound") !== "off";

  // Estado local de seleção auxiliar (ex.: alvo de ação ou cartas mantidas na troca)
  let pendingActionChoice = null; // { action_type, guessed_role }
  let selectedKeepRoles = [];

  const $ = (id) => document.getElementById(id);
  if (pendingUrlSala) $("input-room-code").value = pendingUrlSala;

  let audioCtx = null;
  function playSound(type) {
    if (!soundEnabled) return;
    try {
      if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      if (audioCtx.state === "suspended") audioCtx.resume();
      const now = audioCtx.currentTime;
      const osc = audioCtx.createOscillator();
      const gain = audioCtx.createGain();
      osc.connect(gain);
      gain.connect(audioCtx.destination);
      const map = { card: 480, reveal: 660, start: 550 };
      osc.type = "triangle";
      osc.frequency.setValueAtTime(map[type] || 440, now);
      gain.gain.setValueAtTime(0.12, now);
      gain.gain.exponentialRampToValueAtTime(0.001, now + 0.14);
      osc.start(now);
      osc.stop(now + 0.14);
    } catch (_) {}
  }

  function showView(viewId) {
    document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
    $(viewId).classList.add("active");
    const inRoom = viewId !== "view-home";
    $("room-header-pill").classList.toggle("hidden", !inRoom);
    $("btn-leave").classList.toggle("hidden", !inRoom);
  }

  function showToast(msg, isError = false) {
    const el = document.createElement("div");
    el.className = "toast" + (isError ? " error" : "");
    el.textContent = msg;
    $("toast-container").appendChild(el);
    setTimeout(() => el.remove(), 3500);
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function getInviteUrl() {
    return `${window.location.origin}/?sala=${state ? state.room_code : ""}`;
  }

  function copyInviteLink() {
    if (!state) return;
    navigator.clipboard.writeText(getInviteUrl())
      .then(() => showToast("🔗 Link da sala copiado!"))
      .catch(() => showToast(`Código: ${state.room_code}`));
  }

  function shareWhatsApp() {
    if (!state) return;
    const url = getInviteUrl();
    const txt = encodeURIComponent(`🕶️ Bora jogar COUP (2 a 10 jogadores)?\nSala ${state.room_code}:\n${url}`);
    window.open(`https://wa.me/?text=${txt}`, "_blank");
  }

  function openQRModal() {
    if (!state) return;
    $("qr-room-code").textContent = state.room_code;
    $("qr-image").src = `https://api.qrserver.com/v1/create-qr-code/?size=220x220&data=${encodeURIComponent(getInviteUrl())}`;
    $("modal-qr").classList.remove("hidden");
  }

  function tryAutoReconnect() {
    if (reconnectPending) return;
    const fromInvite = Boolean(pendingUrlSala);
    const roomToRejoin = pendingUrlSala || state?.room_code || savedRoom;
    if (!roomToRejoin || (!fromInvite && !myToken)) return;
    reconnectPending = true;
    socket.emit("join_room_request", {
      room_code: roomToRejoin,
      name: localStorage.getItem("coup_name") || $("input-name").value.trim() || "Agente",
      avatar: selectedAvatar,
      token: fromInvite ? null : myToken,
      auto_reconnect: !fromInvite,
    });
  }

  async function loadMeta() {
    try {
      const res = await fetch("/api/meta");
      metaData = await res.json();
      renderAvatarGrid(metaData.avatars);
      renderRulesModal();
      if (state) renderState();
    } catch (_) {}
  }

  function renderAvatarGrid(avatars) {
    const grid = $("avatar-grid");
    grid.innerHTML = "";
    avatars.forEach((av) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "avatar-opt" + (av === selectedAvatar ? " selected" : "");
      b.textContent = av;
      b.onclick = () => {
        selectedAvatar = av;
        localStorage.setItem("coup_avatar", av);
        document.querySelectorAll(".avatar-opt").forEach((x) => x.classList.remove("selected"));
        b.classList.add("selected");
      };
      grid.appendChild(b);
    });
  }

  function renderRulesModal() {
    if (!metaData) return;
    const rolesHtml = Object.values(metaData.roles)
      .map((r) => `<li><strong>${r.icon} ${r.name}:</strong> ${r.action_desc} <em>(${r.block_label})</em></li>`)
      .join("");
    $("rules-dynamic-body").innerHTML = `
      <h4>🎯 Objetivo</h4>
      <p>Elimine todas as cartas de influência dos adversários (cada jogador começa com 2; cada perda revela 1 carta). Com 10+ moedas no início do turno, o <strong>Golpe de Estado</strong> é obrigatório.</p>
      <h4>🎭 Personagens & Habilidades</h4>
      <ul>${rolesHtml}</ul>
      <h4>⚡ Contestação e Bloqueio</h4>
      <p>Qualquer jogador pode <strong>Contestar</strong> uma alegação de personagem: se quem alegou não tiver a carta, perde 1 influência; se tiver, quem contestou perde 1 influência e a carta provada é reembaralhada.</p>
    `;
  }

  $("btn-create-room").onclick = () => {
    const name = $("input-name").value.trim() || "Comandante";
    localStorage.setItem("coup_name", name);
    socket.emit("create_room", { name, avatar: selectedAvatar, token: myToken });
  };

  $("btn-join-room").onclick = () => {
    const code = $("input-room-code").value.trim().toUpperCase();
    if (!code) return showToast("Digite o código da sala!", true);
    const name = $("input-name").value.trim() || "Agente";
    localStorage.setItem("coup_name", name);
    socket.emit("join_room_request", { room_code: code, name, avatar: selectedAvatar, token: myToken });
  };

  $("btn-leave").onclick = () => {
    if (!confirm("Sair da sala?")) return;
    socket.emit("leave_room_request");
    localStorage.removeItem("coup_room");
    savedRoom = null;
    state = null;
    showView("view-home");
  };

  $("btn-copy-link").onclick = copyInviteLink;
  $("btn-lobby-copy").onclick = copyInviteLink;
  $("btn-share-wa").onclick = shareWhatsApp;
  $("btn-lobby-wa").onclick = shareWhatsApp;
  $("btn-lobby-qr").onclick = openQRModal;
  $("btn-close-qr").onclick = () => $("modal-qr").classList.add("hidden");
  $("btn-rules").onclick = () => $("modal-rules").classList.remove("hidden");
  $("btn-close-rules").onclick = () => $("modal-rules").classList.add("hidden");
  $("btn-add-bot").onclick = () => socket.emit("add_bot");

  $("btn-sound").textContent = soundEnabled ? "🔊" : "🔇";
  $("btn-sound").onclick = () => {
    soundEnabled = !soundEnabled;
    localStorage.setItem("coup_sound", soundEnabled ? "on" : "off");
    $("btn-sound").textContent = soundEnabled ? "🔊" : "🔇";
  };

  function pushConfig(partial) {
    if (!state || !state.me.is_host) return;
    socket.emit("update_config", { ...state.config, ...partial });
  }

  $("cfg-max-players").oninput = (e) => { $("lbl-max-players").textContent = e.target.value; };
  $("cfg-max-players").onchange = (e) => pushConfig({ max_players: Number(e.target.value) });

  $("cfg-timer").oninput = (e) => {
    const v = Number(e.target.value);
    $("lbl-timer").textContent = v === 0 ? "Sem limite" : `${v}s`;
  };
  $("cfg-timer").onchange = (e) => pushConfig({ timer_seconds: Number(e.target.value) });
  $("cfg-random-mutator").onchange = (e) => pushConfig({ random_mutator: e.target.checked });

  $("btn-start-game").onclick = () => socket.emit("start_game");
  $("btn-play-again").onclick = () => socket.emit("start_game");
  $("btn-back-lobby").onclick = () => socket.emit("return_lobby");

  document.querySelectorAll(".react-btn").forEach((btn) => {
    btn.onclick = () => socket.emit("send_reaction", { emoji: btn.dataset.emoji });
  });

  let lastPhaseKey = null;

  function renderState() {
    if (!state) return;
    const phaseKey = `${state.phase}|${state.turn_number}`;
    if (phaseKey !== lastPhaseKey) {
      lastPhaseKey = phaseKey;
      pendingActionChoice = null;
      selectedKeepRoles = [];
    }
    $("header-room-code").textContent = state.room_code;
    if (state.phase === "lobby") {
      showView("view-lobby");
      renderLobby();
    } else if (state.phase === "game_over") {
      showView("view-gameover");
      renderGameOver();
    } else {
      showView("view-game");
      renderGame();
    }
  }

  function renderLobby() {
    $("lobby-count").textContent = state.players.length;
    $("lobby-max").textContent = state.config.max_players;
    $("lobby-code-big").textContent = state.room_code;

    const list = $("lobby-players-list");
    list.innerHTML = "";
    state.players.forEach((p) => {
      const div = document.createElement("div");
      div.className = "player-tile" + (p.connected || p.is_bot ? "" : " offline");
      div.innerHTML = `
        <div class="player-tile-left">
          <span style="font-size:1.3rem">${escapeHtml(p.avatar)}</span>
          <div>
            <div class="player-tile-name">${escapeHtml(p.name)} ${p.id === state.me.id ? "(Você)" : ""}${!p.is_bot && !p.connected ? " 📴" : ""}</div>
            ${p.is_host ? '<div class="host-crown">👑 Anfitrião</div>' : ""}
          </div>
        </div>
      `;
      list.appendChild(div);
    });

    const isHost = state.me.is_host;
    $("host-start-area").classList.toggle("hidden", !isHost);
    $("guest-wait-area").classList.toggle("hidden", isHost);
    $("btn-add-bot").classList.toggle("hidden", !isHost);

    if (metaData) {
      const mGrid = $("modes-grid");
      mGrid.innerHTML = "";
      Object.values(metaData.game_modes).forEach((m) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "mode-card" + (state.config.mode === m.id ? " active" : "");
        b.disabled = !isHost;
        b.innerHTML = `<div class="mode-card-title">${m.icon} ${m.name}</div><div class="mode-card-desc">${m.desc}</div>`;
        b.onclick = () => pushConfig({ mode: m.id });
        mGrid.appendChild(b);
      });
    }

    $("cfg-max-players").value = state.config.max_players;
    $("cfg-max-players").disabled = !isHost;
    $("lbl-max-players").textContent = state.config.max_players;

    $("cfg-timer").value = state.config.timer_seconds;
    $("cfg-timer").disabled = !isHost || state.config.mode === "relampago";
    $("lbl-timer").textContent = state.config.timer_seconds === 0 ? "Sem limite" : `${state.config.timer_seconds}s`;

    $("cfg-random-mutator").checked = state.config.random_mutator;
    $("cfg-random-mutator").disabled = !isHost;
  }

  function updateTimerUI(rem, active) {
    const box = $("game-timer-box");
    box.classList.toggle("hidden", !active);
    $("game-timer-val").textContent = rem;
    box.classList.toggle("urgent", active && rem <= 8);
  }

  function renderGame() {
    const strip = $("scoreboard-strip");
    strip.innerHTML = "";
    state.players.forEach((p) => {
      const pill = document.createElement("div");
      const facBadge = state.uses_factions ? `<span class="status-badge-sm">${p.faction === "loyalist" ? "🔵" : "🔴"}</span>` : "";
      pill.className = "score-pill"
        + (p.is_turn ? " is-judge" : "")
        + (!p.alive ? " offline" : "")
        + (p.id === state.me.id ? " is-me" : "");
      const lost = (p.cards || [])
        .filter((c) => c.revealed)
        .map((c) => `<span title="${escapeHtml(c.name)}">${escapeHtml(c.icon)}</span>`)
        .join("");
      const lostBadge = lost ? `<span class="status-badge-sm" title="Influências reveladas">☠️ ${lost}</span>` : "";
      const offBadge = !p.is_bot && !p.connected ? `<span class="status-badge-sm" title="Desconectado">📴</span>` : "";
      pill.innerHTML = `
        <span>${escapeHtml(p.avatar)}</span>
        <strong>${escapeHtml(p.name)}</strong>
        <span class="score-num">💰 ${p.coins}</span>
        <span class="status-badge-sm">🂠 ${p.alive_count}</span>
        ${lostBadge}
        ${facBadge}
        ${offBadge}
      `;
      strip.appendChild(pill);
    });

    $("game-turn-num").textContent = state.turn_number;
    const modeObj = metaData?.game_modes?.[state.config.mode];
    $("game-mode-badge").textContent = modeObj ? `${modeObj.icon} ${modeObj.name}` : state.config.mode;
    $("game-mutator-badge").textContent = `🎲 ${state.mutator.name}`;
    $("game-deck-count").textContent = state.deck_count;
    $("seed-badge").textContent = `SEED #${state.match_seed}`;

    const trBadge = $("game-treasury-badge");
    trBadge.classList.toggle("hidden", !state.uses_factions);
    trBadge.textContent = `🏦 TESOURO: ${state.treasury_reserve}`;

    $("my-coins-badge").textContent = `💰 ${state.me.coins} moedas`;
    $("my-faction-label").textContent = state.uses_factions
      ? (state.me.faction === "loyalist" ? "🔵 LEALISTA" : "🔴 REFORMISTA")
      : `${state.me.cards.filter((c) => !c.revealed).length} vivas`;

    updateTimerUI(state.timer_remaining, state.timer_active);
    renderActionPanel();
    renderLogs();
    renderMyCards();
  }

  const ACTION_NAMES = {
    foreign_aid: "Ajuda Externa", tax: "Taxar", assassinate: "Assassinar", steal: "Extorquir",
    exchange: "Trocar Cartas", inquire: "Inquirir", cooperate: "Cooperação", gamble: "Especular",
    disorder: "Desordem", share: "Partilhar", embezzle: "Desviar o Tesouro",
  };

  function describePending() {
    const p = state.pending;
    if (!p) return "";
    if (p.action === "embezzle") return `${p.actor_name} tenta Desviar o Tesouro (alega NÃO ter Duque)`;
    if (p.action === "foreign_aid") return `${p.actor_name} pede Ajuda Externa`;
    const role = p.claim_role ? metaData?.roles?.[p.claim_role] : null;
    const tgt = p.target_name ? ` em ${p.target_name}` : "";
    const who = role ? `${role.icon} ${role.name}` : "";
    return `${p.actor_name} declara ${who} → ${ACTION_NAMES[p.action] || p.action}${tgt}`;
  }

  function waitingText() {
    const w = state.pending?.waiting_on || [];
    return w.length ? `Aguardando: ${w.join(", ")}` : "";
  }

  function addButton(box, label, cls, onClick, extra = {}) {
    const btn = document.createElement("button");
    btn.className = `btn ${cls} full-width`;
    btn.style.marginBottom = "8px";
    btn.textContent = label;
    if (extra.disabled) btn.disabled = true;
    btn.onclick = onClick;
    box.appendChild(btn);
    return btn;
  }

  function addHint(box, text) {
    const p = document.createElement("p");
    p.className = "hint-text";
    p.textContent = text;
    box.appendChild(p);
  }

  function renderActionPanel() {
    const box = $("action-controls");
    const title = $("action-panel-title");
    const status = $("round-status-text");
    box.innerHTML = "";

    const turnPlayer = state.players.find((p) => p.id === state.turn_id);
    const turnName = turnPlayer ? `${turnPlayer.avatar} ${turnPlayer.name}` : "---";
    const roles = metaData?.roles || {};
    const has = (r) => (state.available_roles || []).includes(r);

    if (!state.me.alive && state.phase !== "game_over") {
      title.textContent = "VOCÊ FOI ELIMINADO";
      status.textContent = "Acompanhe a partida como espectador.";
      addHint(box, "Você perdeu todas as influências. Continue acompanhando o log da conspiração.");
      return;
    }

    if (state.phase === "turn_action") {
      title.textContent = state.me.is_turn ? "SUA VEZ DE AGIR" : `TURNO DE ${turnPlayer?.name || ""}`;
      status.textContent = state.me.is_turn
        ? (state.me.coins >= 10 ? "⚠️ 10+ moedas! Golpe de Estado obrigatório." : "Escolha uma ação ou blefe.")
        : `⏳ Aguardando ${turnName} escolher uma ação...`;

      if (!state.me.is_turn) {
        addHint(box, `Aguardando o movimento de ${turnName}...`);
        return;
      }

      // Passo 1: escolher o alvo
      if (pendingActionChoice && pendingActionChoice.step === "target") {
        const targets = state.players.filter((p) => p.alive && p.id !== state.me.id);
        const lbl = document.createElement("p");
        lbl.style.cssText = "margin-bottom:10px;font-weight:700;";
        lbl.textContent = "Escolha o alvo:";
        box.appendChild(lbl);
        targets.forEach((t) => {
          const factionTag = state.uses_factions ? (t.faction === "loyalist" ? "🔵 " : "🔴 ") : "";
          addButton(box, `${factionTag}${t.avatar} ${t.name} (💰 ${t.coins} | 🂠 ${t.alive_count})`, "btn-sm btn-outline", () => {
            const choice = pendingActionChoice;
            if (choice.action_type === "coup" && state.uses_targeted_coup) {
              pendingActionChoice = { ...choice, step: "role", target_pid: t.id, target_name: t.name };
              renderActionPanel();
              return;
            }
            socket.emit("perform_action", { action_type: choice.action_type, target_pid: t.id });
            pendingActionChoice = null;
          });
        });
        if (pendingActionChoice.action_type === "convert") {
          addButton(box, "🔄 Converter a mim mesmo (-1 moeda)", "btn-sm btn-cyan", () => {
            socket.emit("perform_action", { action_type: "convert", target_pid: "self" });
            pendingActionChoice = null;
          });
        }
        addButton(box, "⬅ Voltar", "btn-xs btn-outline", () => { pendingActionChoice = null; renderActionPanel(); });
        return;
      }

      // Passo 2 (Golpe Cirúrgico): declarar o personagem do alvo
      if (pendingActionChoice && pendingActionChoice.step === "role") {
        const lbl = document.createElement("p");
        lbl.style.cssText = "margin-bottom:6px;font-weight:700;";
        lbl.textContent = `🎯 Golpe Cirúrgico em ${pendingActionChoice.target_name}`;
        box.appendChild(lbl);
        addHint(box, "Acertou o personagem? A carta é eliminada. Errou? Nada acontece e o golpe é gasto.");
        (state.available_roles || []).forEach((rid) => {
          const r = roles[rid];
          if (!r) return;
          addButton(box, `${r.icon} Apostar em ${r.name}`, "btn-sm btn-primary", () => {
            socket.emit("perform_action", {
              action_type: "coup", target_pid: pendingActionChoice.target_pid, guessed_role: rid,
            });
            pendingActionChoice = null;
          });
        });
        addButton(box, "💥 Golpe normal (ele escolhe a carta)", "btn-sm btn-outline", () => {
          socket.emit("perform_action", { action_type: "coup", target_pid: pendingActionChoice.target_pid });
          pendingActionChoice = null;
        });
        addButton(box, "⬅ Voltar", "btn-xs btn-outline", () => { pendingActionChoice = { ...pendingActionChoice, step: "target" }; renderActionPanel(); });
        return;
      }

      const mustCoup = state.me.coins >= 10;
      const actions = [];
      if (!mustCoup) {
        actions.push({ label: "💵 Renda (+1 moeda)", type: "income", cls: "btn-outline", needsTarget: false });
        actions.push({ label: `🤝 Ajuda Externa (+${state.foreign_aid_amount} moedas)`, type: "foreign_aid", cls: "btn-outline", needsTarget: false });
      }
      if (state.me.coins >= state.coup_cost) {
        actions.push({ label: `💥 Golpe de Estado (-${state.coup_cost} moedas)`, type: "coup", cls: "btn-primary", needsTarget: true });
      }
      if (!mustCoup) {
        if (has("duke")) actions.push({ label: "👑 Duque: Taxar (+3)", type: "tax", cls: "btn-outline", needsTarget: false });
        if (has("assassin") && state.me.coins >= state.assassinate_cost) {
          actions.push({ label: `🗡️ Assassino: Assassinar (-${state.assassinate_cost})`, type: "assassinate", cls: "btn-outline", needsTarget: true });
        }
        if (has("captain")) actions.push({ label: "⚓ Capitão: Extorquir (Rouba 2)", type: "steal", cls: "btn-outline", needsTarget: true });
        if (has("inquisitor")) actions.push({ label: "⚖️ Inquisidor: Inspecionar carta", type: "inquire", cls: "btn-outline", needsTarget: true });
        if (has("ambassador")) actions.push({ label: "🎭 Embaixador: Trocar Cartas", type: "exchange", cls: "btn-outline", needsTarget: false });
        if (state.uses_factions) {
          actions.push({ label: "🔄 Converter Facção", type: "convert", cls: "btn-cyan", needsTarget: true });
          if (state.treasury_reserve > 0) {
            actions.push({ label: `🏦 Desviar Tesouro (${state.treasury_reserve}💰) — alega NÃO ter Duque`, type: "embezzle", cls: "btn-gold", needsTarget: false });
          }
        }
        if (has("bureaucrat")) actions.push({ label: "📋 Burocrata: Cooperação (+3 / +1)", type: "cooperate", cls: "btn-outline", needsTarget: true });
        if (has("speculator")) actions.push({ label: "📈 Especulador: Dobrar saldo (até +5)", type: "gamble", cls: "btn-outline", needsTarget: false });
        if (has("jester")) actions.push({ label: "🃏 Bobo: Desordem (Troca)", type: "disorder", cls: "btn-outline", needsTarget: true });
        if (has("socialist")) actions.push({ label: "🚩 Socialista: Partilhar (1 de todos)", type: "share", cls: "btn-outline", needsTarget: false });
      }

      actions.forEach((a) => {
        addButton(box, a.label, `btn-sm ${a.cls}`, () => {
          if (a.needsTarget) {
            pendingActionChoice = { action_type: a.type, step: "target" };
            renderActionPanel();
          } else {
            socket.emit("perform_action", { action_type: a.type });
          }
        });
      });
      return;
    }

    if (state.phase === "challenge_action" && state.pending) {
      title.textContent = "CONTESTAR AÇÃO?";
      status.textContent = `⚡ ${describePending()}`;
      const p = state.pending;
      const info = document.createElement("p");
      info.style.cssText = "margin-bottom:10px;font-weight:700;";
      info.textContent = describePending();
      box.appendChild(info);

      if (state.me.can_react) {
        const isEmbezzle = p.action === "embezzle";
        addButton(box, isEmbezzle ? "⚔️ CONTESTAR (ele TEM Duque!)" : "⚔️ CONTESTAR BLEFE!", "btn-primary", () => socket.emit("challenge_claim"));
        if (state.me.can_block) {
          (p.blockable_by || []).forEach((rId) => {
            const role = roles[rId];
            if (!role) return;
            addButton(box, `🛡️ BLOQUEAR COM ${role.name.toUpperCase()}`, "btn-cyan", () => socket.emit("declare_block", { block_role: rId }));
          });
        }
        addButton(box, "Passar", "btn-outline", () => socket.emit("pass_window"));
      } else if (p.actor_id === state.me.id) {
        addHint(box, "Aguardando reações dos outros agentes...");
      } else {
        addHint(box, "Você passou. " + waitingText());
      }
      return;
    }

    if (state.phase === "block_window" && state.pending) {
      const p = state.pending;
      title.textContent = "JANELA DE BLOQUEIO";
      status.textContent = `🛡️ ${describePending()}. ${p.block_target_only ? "Só o alvo pode bloquear." : "Alguém bloqueia?"}`;
      const info = document.createElement("p");
      info.style.cssText = "margin-bottom:10px;font-weight:700;";
      info.textContent = describePending();
      box.appendChild(info);

      if (state.me.can_react) {
        (p.blockable_by || []).forEach((rId) => {
          const role = roles[rId];
          if (!role) return;
          addButton(box, `🛡️ BLOQUEAR (${role.name})`, "btn-cyan", () => socket.emit("declare_block", { block_role: rId }));
        });
        addButton(box, "Não Bloquear", "btn-outline", () => socket.emit("pass_window"));
      } else {
        addHint(box, p.block_target_only ? `Aguardando ${p.target_name || "o alvo"} decidir se bloqueia...` : waitingText() || "Aguardando bloqueios...");
      }
      return;
    }

    if (state.phase === "challenge_block" && state.pending) {
      const p = state.pending;
      const blockRole = roles[p.block_role];
      title.textContent = "CONTESTAR BLOQUEIO?";
      status.textContent = `🛡️ ${p.blocker_name} declarou bloqueio${blockRole ? ` com ${blockRole.name}` : ""}!`;
      if (state.me.can_react) {
        addButton(box, "⚔️ CONTESTAR BLOQUEIO!", "btn-primary", () => socket.emit("challenge_claim"));
        addButton(box, "Aceitar Bloqueio", "btn-outline", () => socket.emit("pass_window"));
      } else if (p.blocker_id === state.me.id) {
        addHint(box, "Aguardando os outros aceitarem ou contestarem seu bloqueio...");
      } else {
        addHint(box, "Você aceitou o bloqueio. " + waitingText());
      }
      return;
    }

    if (state.phase === "inquisitor_inspect" && state.pending) {
      title.textContent = "INSPEÇÃO DO INQUISIDOR";
      if (state.pending.actor_id === state.me.id) {
        const role = roles[state.pending.inspected_role];
        status.textContent = `Você inspecionou uma carta de ${state.pending.target_name}.`;
        const info = document.createElement("p");
        info.style.cssText = "font-weight:700;margin-bottom:10px;";
        info.textContent = `Carta observada: ${role ? `${role.icon} ${role.name}` : "influência desconhecida"}`;
        box.appendChild(info);
        addButton(box, "🔄 Forçar troca da carta", "btn-primary", () => socket.emit("inquisitor_choice", { force_exchange: true }), { disabled: state.deck_count < 1 });
        addButton(box, "Manter a carta", "btn-outline", () => socket.emit("inquisitor_choice", { force_exchange: false }));
      } else {
        status.textContent = `${state.pending.actor_name} está inspecionando uma carta.`;
        addHint(box, "Aguardando a decisão do Inquisidor...");
      }
      return;
    }

    if (state.phase === "choose_loss" && state.pending) {
      title.textContent = "PERDA DE INFLUÊNCIA";
      status.textContent = `💀 ${state.pending.victim_name} deve escolher qual carta revelar!`;
      if (state.pending.victim_id === state.me.id) {
        const m = document.createElement("p");
        m.style.cssText = "font-weight:700;color:var(--neon-pink);";
        m.textContent = "Clique em uma das suas cartas vivas abaixo para revelar!";
        box.appendChild(m);
      } else {
        addHint(box, `Aguardando ${state.pending.victim_name} escolher uma carta...`);
      }
      return;
    }

    if (state.phase === "exchange_choice" && state.pending) {
      const kc = state.pending.keep_count || 1;
      title.textContent = `TROCAR CARTAS (MANTENHA ${kc})`;
      status.textContent = `🎭 ${state.pending.actor_name} está escolhendo cartas...`;
      if (state.pending.actor_id === state.me.id) {
        const lbl = document.createElement("p");
        lbl.style.cssText = "margin-bottom:8px;font-size:0.85rem;";
        lbl.textContent = `Escolha ${kc} carta(s) para manter (${selectedKeepRoles.length}/${kc}):`;
        box.appendChild(lbl);
        (state.pending.exchange_pool || []).forEach((roleId, i) => {
          const r = roles[roleId] || { icon: "🃏", name: roleId };
          const key = `${roleId}#${i}`;
          const isPicked = selectedKeepRoles.includes(key);
          const b = addButton(box, `${isPicked ? "✅ " : ""}${r.icon} ${r.name}`, `btn-sm ${isPicked ? "btn-cyan" : "btn-outline"}`, () => {
            if (isPicked) selectedKeepRoles = selectedKeepRoles.filter((x) => x !== key);
            else {
              if (selectedKeepRoles.length >= kc) selectedKeepRoles.shift();
              selectedKeepRoles.push(key);
            }
            renderActionPanel();
          });
          b.style.marginBottom = "6px";
        });
        addButton(box, "Confirmar Mão", "btn-primary", () => {
          const roleIds = selectedKeepRoles.map((k) => k.split("#")[0]);
          socket.emit("complete_exchange", { kept_role_ids: roleIds });
          selectedKeepRoles = [];
        }, { disabled: selectedKeepRoles.length !== kc });
      } else {
        addHint(box, "Aguardando troca de cartas...");
      }
    }
  }

  function renderMyCards() {
    const wrap = $("my-influence-cards");
    wrap.innerHTML = "";
    const mustPickLoss = state.phase === "choose_loss" && state.pending?.victim_id === state.me.id;

    state.me.cards.forEach((c) => {
      const card = document.createElement("div");
      card.className = "white-card"
        + (c.revealed ? " disabled" : "")
        + (mustPickLoss && !c.revealed ? " reboot-selected" : "");
      card.style.borderColor = c.revealed ? "#334155" : c.color;
      card.innerHTML = `
        <div style="font-size:1.8rem;">${escapeHtml(c.icon)}</div>
        <div style="font-size:1rem;">${escapeHtml(c.name)}</div>
        <div class="white-card-foot">
          <span>${c.revealed ? "REVELADA (FORA)" : "OCULTA"}</span>
          <span>COUP</span>
        </div>
      `;
      if (mustPickLoss && !c.revealed) {
        card.onclick = () => socket.emit("choose_loss_card", { card_uid: c.uid });
      }
      wrap.appendChild(card);
    });
  }

  function renderLogs() {
    const el = $("game-logs");
    el.innerHTML = (state.logs || [])
      .map((l) => `<div class="history-item"><div class="history-black">${escapeHtml(l.text)}</div></div>`)
      .join("");
  }

  function renderGameOver() {
    const w = state.winner;
    if (!w) return;
    $("gameover-title").textContent = `${w.winner_avatar} ${w.winner_name}`;
    $("gameover-sub").textContent = `Seed #${w.match_seed} • Mutador: ${w.mutator} • 💰 ${w.winner_coins} moedas`;
    $("gameover-ranking").innerHTML = (w.ranking || [])
      .map((r, i) => `
        <div class="rank-row ${i === 0 ? "top1" : ""}">
          <span><strong>#${i + 1}</strong> ${escapeHtml(r.avatar)} ${escapeHtml(r.name)} ${r.alive ? "" : "(Eliminado)"}</span>
          <span class="score-num">💰 ${r.coins}</span>
        </div>
      `).join("");

    const isHost = state.me.is_host;
    $("btn-play-again").classList.toggle("hidden", !isHost);
    $("btn-back-lobby").classList.toggle("hidden", !isHost);
    $("gameover-guest-wait").classList.toggle("hidden", isHost);
  }

  function spawnFloatingReaction(emoji, sender) {
    const el = document.createElement("div");
    el.className = "float-emoji";
    el.style.left = `${12 + Math.random() * 76}%`;
    el.innerHTML = `<span>${escapeHtml(emoji)}</span><span class="float-sender">${escapeHtml(sender)}</span>`;
    $("reactions-layer").appendChild(el);
    setTimeout(() => el.remove(), 2600);
  }

  socket.on("connect", () => {
    if (!metaData) loadMeta();
    tryAutoReconnect();
  });
  socket.on("disconnect", () => { reconnectPending = false; });
  socket.on("joined_success", (data) => {
    reconnectPending = false;
    myToken = data.token;
    savedRoom = data.room_code;
    pendingUrlSala = null;
    localStorage.setItem("coup_token", myToken);
    localStorage.setItem("coup_room", data.room_code);
    if (window.location.search) window.history.replaceState({}, document.title, window.location.pathname);
  });
  socket.on("session_expired", () => {
    reconnectPending = false;
    localStorage.removeItem("coup_room");
    savedRoom = null;
    state = null;
    showView("view-home");
  });
  socket.on("room_state", (newState) => {
    state = newState;
    renderState();
  });
  socket.on("timer_tick", (d) => {
    if (state) {
      state.timer_remaining = d.remaining;
      state.timer_active = d.active;
      updateTimerUI(d.remaining, d.active);
    }
  });
  socket.on("toast", (d) => showToast(d.message));
  socket.on("error_msg", (d) => { reconnectPending = false; showToast(d.message, true); });
  socket.on("sound_cue", (d) => playSound(d.sound));
  socket.on("floating_reaction", (d) => spawnFloatingReaction(d.emoji, d.sender));

  loadMeta();
})();

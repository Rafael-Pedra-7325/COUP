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

  function renderState() {
    if (!state) return;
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
            <div class="player-tile-name">${escapeHtml(p.name)} ${p.id === state.me.id ? "(Você)" : ""}</div>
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
      pill.innerHTML = `
        <span>${escapeHtml(p.avatar)}</span>
        <strong>${escapeHtml(p.name)}</strong>
        <span class="score-num">💰 ${p.coins}</span>
        <span class="status-badge-sm">🂠 ${p.alive_count}</span>
        ${facBadge}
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

  function renderActionPanel() {
    const box = $("action-controls");
    const title = $("action-panel-title");
    const status = $("round-status-text");
    box.innerHTML = "";

    const turnPlayer = state.players.find((p) => p.id === state.turn_id);
    const turnName = turnPlayer ? `${turnPlayer.avatar} ${turnPlayer.name}` : "---";

    if (state.phase === "turn_action") {
      title.textContent = state.me.is_turn ? "SUA VEZ DE AGIR" : `TURNO DE ${turnPlayer?.name || ""}`;
      status.textContent = state.me.is_turn
        ? (state.me.coins >= 10 ? "⚠️ 10+ moedas! Golpe de Estado obrigatório." : "Escolha uma ação ou blefe.")
        : `⏳ Aguardando ${turnName} escolher uma ação...`;

      if (!state.me.is_turn || !state.me.alive) {
        box.innerHTML = `<p class="hint-text">Aguardando o movimento de ${escapeHtml(turnName)}...</p>`;
        return;
      }

      if (pendingActionChoice) {
        const targets = state.players.filter((p) => p.alive && p.id !== state.me.id);
        box.innerHTML = `<p style="margin-bottom:10px;font-weight:700;">Escolha o alvo:</p>`;
        targets.forEach((t) => {
          const btn = document.createElement("button");
          btn.className = "btn btn-sm btn-outline full-width";
          btn.style.marginBottom = "8px";
          btn.textContent = `${t.avatar} ${t.name} (💰 ${t.coins} | 🂠 ${t.alive_count})`;
          btn.onclick = () => {
            socket.emit("perform_action", {
              action_type: pendingActionChoice.action_type,
              target_pid: t.id,
              guessed_role: pendingActionChoice.guessed_role || null,
            });
            pendingActionChoice = null;
          };
          box.appendChild(btn);
        });

        if (pendingActionChoice.action_type === "convert") {
          const selfBtn = document.createElement("button");
          selfBtn.className = "btn btn-sm btn-cyan full-width";
          selfBtn.style.marginBottom = "8px";
          selfBtn.textContent = "🔄 Converter a mim mesmo (-1 moeda)";
          selfBtn.onclick = () => {
            socket.emit("perform_action", { action_type: "convert", target_pid: "self" });
            pendingActionChoice = null;
          };
          box.appendChild(selfBtn);
        }

        const cancelBtn = document.createElement("button");
        cancelBtn.className = "btn btn-xs btn-outline full-width";
        cancelBtn.textContent = "⬅ Voltar";
        cancelBtn.onclick = () => { pendingActionChoice = null; renderActionPanel(); };
        box.appendChild(cancelBtn);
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
        actions.push({ label: "👑 Duque: Taxar (+3)", type: "tax", cls: "btn-outline", needsTarget: false });
        if (state.me.coins >= state.assassinate_cost) {
          actions.push({ label: `🗡️ Assassino: Assassinar (-${state.assassinate_cost})`, type: "assassinate", cls: "btn-outline", needsTarget: true });
        }
        actions.push({ label: "⚓ Capitão: Extorquir (Rouba 2)", type: "steal", cls: "btn-outline", needsTarget: true });

        const mode = state.config.mode;
        if (mode === "inquisition" || mode === "total_chaos") {
          actions.push({ label: "⚖️ Inquisidor: Inspecionar carta", type: "inquire", cls: "btn-outline", needsTarget: true });
        } else {
          actions.push({ label: "🎭 Embaixador: Trocar Cartas", type: "exchange", cls: "btn-outline", needsTarget: false });
        }

        if (state.uses_factions) {
          actions.push({ label: "🔄 Converter Facção", type: "convert", cls: "btn-cyan", needsTarget: true });
          if (state.treasury_reserve > 0) {
            actions.push({ label: `🏦 Desviar Tesouro (${state.treasury_reserve}💰)`, type: "embezzle", cls: "btn-gold", needsTarget: false });
          }
        }

        if (mode === "promo_chaos") {
          actions.push({ label: "📋 Burocrata: Cooperação (+3 / +1)", type: "cooperate", cls: "btn-outline", needsTarget: true });
          actions.push({ label: "📈 Especulador: Apostar Saldo", type: "gamble", cls: "btn-outline", needsTarget: false });
          actions.push({ label: "🃏 Bobo: Desordem (Troca)", type: "disorder", cls: "btn-outline", needsTarget: true });
          actions.push({ label: "🚩 Socialista: Partilhar (1 de todos)", type: "share", cls: "btn-outline", needsTarget: false });
        }
      }

      actions.forEach((a) => {
        const btn = document.createElement("button");
        btn.className = `btn btn-sm ${a.cls} full-width`;
        btn.style.marginBottom = "8px";
        btn.textContent = a.label;
        btn.onclick = () => {
          if (a.needsTarget) {
            let guessed = null;
            if (a.type === "coup" && state.uses_targeted_coup) {
              const roleChoices = Object.keys(metaData?.roles || {}).join(", ");
              guessed = prompt(`Golpe Cirúrgico! Digite o ID de um personagem (${roleChoices}) ou deixe vazio:`) || null;
            }
            pendingActionChoice = { action_type: a.type, guessed_role: guessed };
            renderActionPanel();
          } else {
            socket.emit("perform_action", { action_type: a.type });
          }
        };
        box.appendChild(btn);
      });
      return;
    }

    if (state.phase === "challenge_action" && state.pending) {
      title.textContent = "CONTESTAR AÇÃO?";
      status.textContent = `⚡ ${state.pending.actor_name} fez uma declaração! Contestar ou passar?`;
      if (state.me.alive && state.pending.actor_id !== state.me.id) {
        const chBtn = document.createElement("button");
        chBtn.className = "btn btn-primary full-width";
        chBtn.style.marginBottom = "8px";
        chBtn.textContent = "⚔️ CONTESTAR BLEFE!";
        chBtn.onclick = () => socket.emit("challenge_claim");
        box.appendChild(chBtn);

        if (state.pending.blockable_by && state.pending.blockable_by.length) {
          state.pending.blockable_by.forEach((rId) => {
            const role = metaData?.roles?.[rId];
            if (!role) return;
            const bBtn = document.createElement("button");
            bBtn.className = "btn btn-cyan full-width";
            bBtn.style.marginBottom = "8px";
            bBtn.textContent = `🛡️ BLOQUEAR COM ${role.name.toUpperCase()}`;
            bBtn.onclick = () => socket.emit("declare_block", { block_role: rId });
            box.appendChild(bBtn);
          });
        }

        const passBtn = document.createElement("button");
        passBtn.className = "btn btn-outline full-width";
        passBtn.textContent = "Passar";
        passBtn.onclick = () => socket.emit("pass_window");
        box.appendChild(passBtn);
      } else {
        box.innerHTML = `<p class="hint-text">Aguardando reações dos outros agentes...</p>`;
      }
      return;
    }

    if (state.phase === "block_window" && state.pending) {
      title.textContent = "JANELA DE BLOQUEIO";
      status.textContent = `🛡️ ${state.pending.actor_name} pediu Ajuda Externa. Alguém bloqueia?`;
      if (state.me.alive && state.pending.actor_id !== state.me.id) {
        (state.pending.blockable_by || []).forEach((rId) => {
          const role = metaData?.roles?.[rId];
          if (!role) return;
          const btn = document.createElement("button");
          btn.className = "btn btn-cyan full-width";
          btn.style.marginBottom = "8px";
          btn.textContent = `🛡️ BLOQUEAR (${role.name})`;
          btn.onclick = () => socket.emit("declare_block", { block_role: rId });
          box.appendChild(btn);
        });
        const passBtn = document.createElement("button");
        passBtn.className = "btn btn-outline full-width";
        passBtn.textContent = "Não Bloquear";
        passBtn.onclick = () => socket.emit("pass_window");
        box.appendChild(passBtn);
      } else {
        box.innerHTML = `<p class="hint-text">Aguardando bloqueios...</p>`;
      }
      return;
    }

    if (state.phase === "challenge_block" && state.pending) {
      title.textContent = "CONTESTAR BLOQUEIO?";
      status.textContent = `🛡️ ${state.pending.blocker_name} declarou bloqueio!`;
      if (state.me.alive && state.pending.blocker_id !== state.me.id) {
        const chBtn = document.createElement("button");
        chBtn.className = "btn btn-primary full-width";
        chBtn.style.marginBottom = "8px";
        chBtn.textContent = "⚔️ CONTESTAR BLOQUEIO!";
        chBtn.onclick = () => socket.emit("challenge_claim");
        box.appendChild(chBtn);

        const passBtn = document.createElement("button");
        passBtn.className = "btn btn-outline full-width";
        passBtn.textContent = "Aceitar Bloqueio";
        passBtn.onclick = () => socket.emit("pass_window");
        box.appendChild(passBtn);
      } else {
        box.innerHTML = `<p class="hint-text">Aguardando decisão sobre o bloqueio...</p>`;
      }
      return;
    }

    if (state.phase === "inquisitor_inspect" && state.pending) {
      title.textContent = "INSPEÇÃO DO INQUISIDOR";
      if (state.pending.actor_id === state.me.id) {
        const role = metaData?.roles?.[state.pending.inspected_role];
        status.textContent = `Você inspecionou uma carta de ${state.pending.target_name}.`;
        box.innerHTML = `<p style="font-weight:700;margin-bottom:10px;">Carta observada: ${escapeHtml(role ? `${role.icon} ${role.name}` : "influência desconhecida")}</p>`;
        const replaceBtn = document.createElement("button");
        replaceBtn.className = "btn btn-primary full-width";
        replaceBtn.style.marginBottom = "8px";
        replaceBtn.textContent = "🔄 Forçar troca da carta";
        replaceBtn.disabled = state.deck_count < 1;
        replaceBtn.onclick = () => socket.emit("inquisitor_choice", { force_exchange: true });
        box.appendChild(replaceBtn);
        const keepBtn = document.createElement("button");
        keepBtn.className = "btn btn-outline full-width";
        keepBtn.textContent = "Manter a carta";
        keepBtn.onclick = () => socket.emit("inquisitor_choice", { force_exchange: false });
        box.appendChild(keepBtn);
      } else {
        status.textContent = `${state.pending.actor_name} está inspecionando uma carta.`;
        box.innerHTML = `<p class="hint-text">Aguardando a decisão do Inquisidor...</p>`;
      }
      return;
    }

    if (state.phase === "choose_loss" && state.pending) {
      title.textContent = "PERDA DE INFLUÊNCIA";
      status.textContent = `💀 ${state.pending.victim_name} deve escolher qual carta revelar!`;
      if (state.pending.victim_id === state.me.id) {
        box.innerHTML = `<p style="font-weight:700;color:var(--neon-pink);">Clique em uma das suas cartas vivas abaixo para revelar!</p>`;
      } else {
        box.innerHTML = `<p class="hint-text">Aguardando ${escapeHtml(state.pending.victim_name)} escolher uma carta...</p>`;
      }
      return;
    }

    if (state.phase === "exchange_choice" && state.pending) {
      const kc = state.pending.keep_count || 1;
      title.textContent = `TROCAR CARTAS (MANTENHA ${kc})`;
      status.textContent = `🎭 ${state.pending.actor_name} está escolhendo cartas...`;
      if (state.pending.actor_id === state.me.id) {
        box.innerHTML = `<p style="margin-bottom:8px;font-size:0.85rem;">Escolha ${kc} carta(s) para manter (${selectedKeepRoles.length}/${kc}):</p>`;
        (state.pending.exchange_pool || []).forEach((roleId, i) => {
          const r = metaData?.roles?.[roleId] || { icon: "🃏", name: roleId };
          const isPicked = selectedKeepRoles.includes(`${roleId}#${i}`);
          const b = document.createElement("button");
          b.className = `btn btn-sm ${isPicked ? "btn-cyan" : "btn-outline"} full-width`;
          b.style.marginBottom = "6px";
          b.textContent = `${isPicked ? "✅ " : ""}${r.icon} ${r.name}`;
          b.onclick = () => {
            const key = `${roleId}#${i}`;
            if (isPicked) selectedKeepRoles = selectedKeepRoles.filter((x) => x !== key);
            else {
              if (selectedKeepRoles.length >= kc) selectedKeepRoles.shift();
              selectedKeepRoles.push(key);
            }
            renderActionPanel();
          };
          box.appendChild(b);
        });

        const confirmBtn = document.createElement("button");
        confirmBtn.className = "btn btn-primary full-width";
        confirmBtn.disabled = selectedKeepRoles.length !== kc;
        confirmBtn.textContent = "Confirmar Mão";
        confirmBtn.onclick = () => {
          const roleIds = selectedKeepRoles.map((k) => k.split("#")[0]);
          socket.emit("complete_exchange", { kept_role_ids: roleIds });
          selectedKeepRoles = [];
        };
        box.appendChild(confirmBtn);
      } else {
        box.innerHTML = `<p class="hint-text">Aguardando troca de cartas...</p>`;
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

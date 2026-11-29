# -*- coding: utf-8 -*-
"""
Motor completo do jogo COUP para 2 a 10 jogadores.
Suporta turnos, contestações (Challenge), bloqueios (Counteraction),
Reformation (Lealistas/Reformistas + Tesouro), Inquisidor, Golpe Cirúrgico,
bots de preenchimento/teste e sementes únicas por partida.
"""

import random
import secrets
import time
import uuid
from coup_data import GAME_MODES, MUTATORS, ROLES, AVATARS


def generate_room_code(existing_codes):
    chars = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    for _ in range(200):
        code = "".join(random.choices(chars, k=5))
        if code not in existing_codes:
            return code
    return "".join(random.choices(chars, k=6))


class InfluenceCard:
    def __init__(self, role_id):
        self.uid = uuid.uuid4().hex[:8]
        self.role_id = role_id
        self.revealed = False

    def to_public(self, owner_view=False):
        role = ROLES[self.role_id]
        if self.revealed or owner_view:
            return {
                "uid": self.uid,
                "role_id": self.role_id,
                "name": role["name"],
                "icon": role["icon"],
                "color": role["color"],
                "revealed": self.revealed,
            }
        return {
            "uid": self.uid,
            "role_id": None,
            "name": "Influência Oculta",
            "icon": "🂠",
            "color": "#64748b",
            "revealed": False,
        }


class CoupPlayer:
    def __init__(self, name, sid, avatar=None, token=None, is_bot=False):
        self.token = token or str(uuid.uuid4())
        self.pid = uuid.uuid4().hex[:10]
        self.sid = sid
        self.name = (name or ("Bot " + self.pid[:4])).strip()[:18]
        self.avatar = avatar if avatar in AVATARS else random.choice(AVATARS)
        self.coins = 2
        self.cards = []  # list[InfluenceCard]
        self.faction = "loyalist"  # "loyalist" | "reformist"
        self.connected = True
        self.is_bot = is_bot
        self.last_seen = time.time()

    @property
    def alive_cards(self):
        return [c for c in self.cards if not c.revealed]

    @property
    def alive(self):
        return len(self.alive_cards) > 0

    def has_role(self, role_id):
        return any((not c.revealed) and c.role_id == role_id for c in self.cards)

    def to_public(self, is_host=False, is_turn=False):
        return {
            "id": self.pid,
            "name": self.name,
            "avatar": self.avatar,
            "coins": self.coins,
            "alive": self.alive,
            "alive_count": len(self.alive_cards),
            "cards": [c.to_public(owner_view=False) for c in self.cards],
            "faction": self.faction,
            "is_host": is_host,
            "is_turn": is_turn,
            "is_bot": self.is_bot,
            "connected": self.connected,
        }


class CoupRoom:
    MIN_PLAYERS = 2
    MAX_PLAYERS = 10
    HOST_GRACE_SECONDS = 20

    def __init__(self, code, host_player):
        self.code = code
        self.created_at = time.time()
        self.last_activity = time.time()
        self.players = {host_player.token: host_player}
        self.player_order = [host_player.token]
        self.host_token = host_player.token

        self.config = {
            "mode": "classico",
            "max_players": 10,
            "timer_seconds": 35,
            "random_mutator": True,
            "selected_mutator": "none",
            "active_roles": ["duke", "assassin", "captain", "ambassador", "contessa"],
        }

        self.match_seed = secrets.token_hex(6)
        self.mutator = MUTATORS[0]
        self.phase = "lobby"  # lobby | turn_action | challenge_action | block_window | challenge_block | choose_loss | exchange_choice | inquisitor_inspect | game_over
        self.turn_token = None
        self.turn_number = 0

        self.court_deck = []  # list[str role_id]
        self.treasury_reserve = 0
        self.pending = None
        self.logs = []
        self.winner_info = None

        self.timer_remaining = 0
        self.timer_active = False

        # Ritmo dos bots / jogadores em piloto automático
        self._agent_sig = None
        self._agent_ready_at = 0.0

    def touch(self):
        self.last_activity = time.time()

    def token_from_pid(self, pid):
        for t, p in self.players.items():
            if p.pid == pid:
                return t
        return None

    def pid_of(self, token):
        p = self.players.get(token)
        return p.pid if p else None

    def human_tokens(self):
        return [t for t in self.player_order if t in self.players and not self.players[t].is_bot]

    def alive_tokens(self):
        return [t for t in self.player_order if t in self.players and self.players[t].alive]

    def _log(self, msg):
        self.logs.insert(0, {"id": uuid.uuid4().hex[:6], "text": msg, "ts": int(time.time())})
        self.logs = self.logs[:40]

    def _uses_factions(self):
        return self.config["mode"] in ("reformation", "total_chaos")

    def _uses_inquisitor(self):
        return self.config["mode"] in ("inquisition", "total_chaos")

    def _uses_targeted_coup(self):
        return self.config["mode"] in ("targeted_coup", "total_chaos")

    def _available_role_ids(self):
        mode = self.config["mode"]
        role_ids = list(dict.fromkeys(r for r in self.config["active_roles"] if r in ROLES))
        if mode in ("inquisition", "total_chaos"):
            role_ids = [r for r in role_ids if r != "ambassador"]
            if "inquisitor" not in role_ids:
                role_ids.append("inquisitor")
        elif mode == "promo_chaos":
            role_ids = list(dict.fromkeys(role_ids + ["bureaucrat", "speculator", "jester", "socialist"]))
        return role_ids

    def _coup_cost(self):
        return 8 if self.mutator["id"] == "inflation" else 7

    def _assassinate_cost(self):
        return 4 if self.mutator["id"] == "inflation" else 3

    def _foreign_aid_amount(self):
        return 3 if self.mutator["id"] == "stimulus" else 2

    def _all_same_faction(self):
        alive = [self.players[t] for t in self.alive_tokens()]
        if not alive:
            return True
        first = alive[0].faction
        return all(p.faction == first for p in alive)

    @staticmethod
    def _deck_copies(player_count):
        # 3 cópias até 6 jogadores; 4 cópias em 7-8; 5 cópias em 9-10
        return 3 if player_count <= 6 else (4 if player_count <= 8 else 5)

    def _block_target_only(self):
        """Extorsão, Assassinato e Desordem só podem ser bloqueados pelo alvo."""
        return bool(self.pending) and self.pending.get("action") in ("steal", "assassinate", "disorder")

    def _block_eligible_tokens(self):
        if not self.pending:
            return []
        actor = self.pending.get("actor")
        if self._block_target_only():
            t = self.pending.get("target")
            if t in self.players and self.players[t].alive and t != actor:
                return [t]
            return []
        return [t for t in self.alive_tokens() if t != actor]

    def _awaiting_tokens(self):
        """Quem ainda precisa responder à janela atual (contestar / bloquear / passar)."""
        if not self.pending:
            return []
        if self.phase == "challenge_action":
            passed = self.pending.get("passed", set())
            return [t for t in self.alive_tokens() if t != self.pending.get("actor") and t not in passed]
        if self.phase == "block_window":
            passed = self.pending.get("passed_block", set())
            return [t for t in self._block_eligible_tokens() if t not in passed]
        if self.phase == "challenge_block":
            passed = self.pending.get("passed_block_challenge", set())
            blocker = self.pending.get("blocker")
            return [t for t in self.alive_tokens() if t != blocker and t not in passed]
        return []

    def _check_window_complete(self):
        """Avança a partida quando ninguém mais precisa responder à janela atual."""
        if self._awaiting_tokens():
            return False
        if self.phase == "challenge_action":
            self._after_action_unchallenged()
            return True
        if self.phase == "block_window":
            self._resolve_action_effect()
            return True
        if self.phase == "challenge_block":
            blocker = self.pending.get("blocker")
            name = self.players[blocker].name if blocker in self.players else "O jogador"
            self._log(f"🛡️ Bloqueio de {name} aceito! Ação cancelada.")
            self._advance_turn()
            return True
        return False

    def _run_next(self, next_action):
        if next_action == "continue_action":
            self._after_action_unchallenged()
        elif next_action in ("resolve_action", "resolve_embezzle"):
            self._resolve_action_effect()
        else:
            self._advance_turn()

    def _prune_disconnected(self, now, grace):
        """Remove humanos que sumiram há mais de `grace` segundos."""
        changed = False
        for t in list(self.human_tokens()):
            p = self.players.get(t)
            if p and not p.connected and now - p.last_seen > grace and len(self.human_tokens()) > 1:
                self.remove_player(t)
                changed = True
        return changed

    def add_player(self, name, sid, avatar=None, token=None, is_bot=False):
        self.touch()
        if token and token in self.players:
            p = self.players[token]
            p.sid = sid
            p.connected = True
            p.last_seen = time.time()
            if name and name.strip():
                p.name = name.strip()[:18]
            if avatar in AVATARS:
                p.avatar = avatar
            return p, True, None

        if self.phase != "lobby":
            return None, False, "A partida já começou. Aguarde a próxima rodada para entrar."

        if len(self.player_order) >= self.config["max_players"]:
            return None, False, f"Sala cheia (máximo {self.config['max_players']} jogadores)."

        base = (name or "Jogador").strip()[:18] or "Jogador"
        existing = {p.name.lower() for p in self.players.values()}
        final_name = base
        idx = 2
        while final_name.lower() in existing:
            final_name = f"{base[:15]} {idx}"
            idx += 1

        p = CoupPlayer(final_name, sid, avatar=avatar, token=token, is_bot=is_bot)
        self.players[p.token] = p
        self.player_order.append(p.token)
        return p, False, None

    def add_bot(self, requester_token):
        if requester_token != self.host_token or self.phase != "lobby":
            return False, "Apenas o anfitrião pode adicionar bots no Lobby."
        if len(self.player_order) >= self.config["max_players"]:
            return False, "Limite de 10 jogadores atingido."
        bot_names = ["Vespera", "Kael", "Nyx", "Moros", "Sable", "Orion", "Lyra", "Zed", "Rhea"]
        used = {p.name for p in self.players.values()}
        available = [n for n in bot_names if f"🤖 {n}" not in used]
        chosen = random.choice(available) if available else f"Unit-{len(self.player_order)+1}"
        self.add_player(f"🤖 {chosen}", sid=None, avatar="🤖", is_bot=True)
        return True, None

    def disconnect_player(self, sid):
        for t, p in self.players.items():
            if p.sid == sid:
                p.connected = False
                p.last_seen = time.time()
                return t
        return None

    def remove_player(self, token):
        if token not in self.players:
            return False
        pending = self.pending or {}
        was_turn = self.turn_token == token
        removed_idx = self.player_order.index(token) if token in self.player_order else None
        was_pending_victim = pending.get("victim") == token
        was_pending_blocker = pending.get("blocker") == token
        p = self.players.pop(token)
        if token in self.player_order:
            self.player_order.remove(token)

        humans = self.human_tokens()
        if self.host_token == token:
            self.host_token = humans[0] if humans else None

        if was_turn and removed_idx is not None and self.player_order:
            # Âncora: o jogador anterior, para o próximo turno cair em quem vinha depois.
            self.turn_token = self.player_order[(removed_idx - 1) % len(self.player_order)]

        if self.phase not in ("lobby", "game_over"):
            alive = self.alive_tokens()
            if len(alive) <= 1:
                self._finish_game(alive[0] if alive else None)
            elif was_turn:
                self._advance_turn()
            elif was_pending_victim:
                next_action = pending.get("next_action", "advance")
                resume_action = pending.get("resume_action")
                if next_action in ("resolve_action", "resolve_embezzle", "continue_action") and resume_action:
                    self.pending = resume_action
                    self._run_next(next_action)
                else:
                    self._advance_turn()
            elif was_pending_blocker and self.phase == "challenge_block":
                self._log(f"🛡️ {p.name} saiu antes de concluir o bloqueio; a ação continua.")
                self._resolve_action_effect()
            elif self.phase in ("challenge_action", "block_window", "challenge_block"):
                self._check_window_complete()
        return True

    def update_config(self, requester_token, data):
        if requester_token != self.host_token or self.phase != "lobby":
            return False, "Apenas o anfitrião pode alterar as configurações no Lobby."

        data = data if isinstance(data, dict) else {}
        prev_mode = self.config["mode"]
        mode = data.get("mode", prev_mode)
        if mode not in GAME_MODES:
            mode = prev_mode
        self.config["mode"] = mode

        try:
            max_p = int(data.get("max_players", self.config["max_players"]))
        except (TypeError, ValueError):
            max_p = self.config["max_players"]
        self.config["max_players"] = max(2, min(10, max_p))

        try:
            timer_s = int(data.get("timer_seconds", self.config["timer_seconds"]))
        except (TypeError, ValueError):
            timer_s = self.config["timer_seconds"]
        timer_s = max(0, min(120, timer_s))
        if mode == "relampago":
            timer_s = 20
        elif prev_mode == "relampago" and timer_s == 20:
            timer_s = 35  # saiu do Relâmpago: volta ao tempo padrão
        self.config["timer_seconds"] = timer_s

        self.config["random_mutator"] = bool(data.get("random_mutator", self.config["random_mutator"]))
        mut_id = data.get("selected_mutator", self.config["selected_mutator"])
        if any(m["id"] == mut_id for m in MUTATORS):
            self.config["selected_mutator"] = mut_id

        roles = data.get("active_roles")
        if isinstance(roles, list) and len(roles) >= 3:
            valid = list(dict.fromkeys(r for r in roles if r in ROLES))
            if len(valid) >= 3:
                self.config["active_roles"] = valid

        self.touch()
        return True, None

    def _build_court_deck(self, player_count, min_cards=0):
        role_ids = self._available_role_ids()

        # Escalonamento oficial para 2 a 10 jogadores; sobe o nº de cópias se faltarem cartas
        copies = self._deck_copies(player_count)
        while len(role_ids) * copies < min_cards:
            copies += 1
        deck = []
        for r in role_ids:
            deck.extend([r] * copies)
        random.shuffle(deck)
        return deck

    def start_game(self, requester_token):
        if requester_token != self.host_token:
            return False, "Apenas o anfitrião pode iniciar a partida."
        if self.phase not in ("lobby", "game_over"):
            return False, "A partida já está em andamento."
        self._prune_disconnected(time.time(), 30)
        if len(self.player_order) < self.MIN_PLAYERS:
            return False, "É necessário pelo menos 2 jogadores para iniciar."

        self.match_seed = secrets.token_hex(6)
        rng = random.Random(self.match_seed)

        if self.config["random_mutator"]:
            self.mutator = rng.choice(MUTATORS)
        else:
            self.mutator = next((m for m in MUTATORS if m["id"] == self.config["selected_mutator"]), MUTATORS[0])

        # Embaralha a ordem dos jogadores para que cada partida tenha nova dinâmica de mesa
        self.player_order = self.player_order[:]
        rng.shuffle(self.player_order)
        if self.host_token in self.player_order:
            # Mantém ordem embaralhada e inicia do primeiro da lista
            pass

        starting_cards = 1 if self.mutator["id"] == "sudden_death" else 2
        # jogadores * cartas iniciais + 3 de folga para trocas
        self.court_deck = self._build_court_deck(
            len(self.player_order), min_cards=len(self.player_order) * starting_cards + 3
        )
        self.treasury_reserve = 0
        self.logs = []
        self.winner_info = None
        self.pending = None
        self.turn_number = 0
        starting_coins = 1 if (len(self.player_order) == 2 and self.config["mode"] == "duel_2p") else 2

        for idx, t in enumerate(self.player_order):
            p = self.players[t]
            p.coins = starting_coins
            p.cards = []
            p.faction = "loyalist"
            for _ in range(starting_cards):
                if self.court_deck:
                    p.cards.append(InfluenceCard(self.court_deck.pop()))
            if self._uses_factions():
                p.faction = "loyalist" if idx % 2 == 0 else "reformist"

        self._agent_sig = None
        self.phase = "turn_action"
        self.turn_token = self.player_order[0]
        self.turn_number = 1
        self._log(f"🎲 Partida iniciada! Seed #{self.match_seed[:6]} • Mutador: {self.mutator['name']}")
        self._start_timer()
        return True, None

    def _start_timer(self):
        sec = self.config["timer_seconds"]
        if sec and sec > 0:
            self.timer_remaining = sec
            self.timer_active = True
        else:
            self.timer_remaining = 0
            self.timer_active = False

    def _advance_turn(self):
        alive = self.alive_tokens()
        if len(alive) <= 1:
            self._finish_game(alive[0] if alive else None)
            return

        cur_idx = self.player_order.index(self.turn_token) if self.turn_token in self.player_order else -1
        for step in range(1, len(self.player_order) + 1):
            candidate = self.player_order[(cur_idx + step) % len(self.player_order)]
            if candidate in self.players and self.players[candidate].alive:
                self.turn_token = candidate
                break

        self.turn_number += 1
        self.phase = "turn_action"
        self.pending = None
        self._start_timer()

    def _finish_game(self, winner_token):
        self.phase = "game_over"
        self.timer_active = False
        winner = self.players.get(winner_token)
        self.winner_info = {
            "winner_id": winner.pid if winner else None,
            "winner_name": winner.name if winner else "Ninguém",
            "winner_avatar": winner.avatar if winner else "💀",
            "winner_coins": winner.coins if winner else 0,
            "match_seed": self.match_seed,
            "mutator": self.mutator["name"],
            "ranking": [
                {
                    "name": p.name,
                    "avatar": p.avatar,
                    "coins": p.coins,
                    "alive": p.alive,
                    "alive_count": len(p.alive_cards),
                }
                for p in sorted(
                    self.players.values(),
                    key=lambda x: (1 if x.alive else 0, len(x.alive_cards), x.coins),
                    reverse=True,
                )
            ],
        }
        self._log(f"🏆 {self.winner_info['winner_avatar']} {self.winner_info['winner_name']} venceu a partida!")

    def perform_action(self, actor_token, action_type, target_pid=None, guessed_role=None):
        self.touch()
        if self.phase != "turn_action":
            return False, "Aguarde a fase de escolha de ação."
        if actor_token != self.turn_token:
            return False, "Não é o seu turno!"

        actor = self.players.get(actor_token)
        if not actor or not actor.alive:
            return False, "Jogador inativo."

        coup_cost = self._coup_cost()
        if actor.coins >= 10 and action_type != "coup":
            return False, "Você tem 10+ moedas! É obrigatório executar um Golpe de Estado (Coup)."

        self_convert = action_type == "convert" and target_pid == "self"
        target_token = actor_token if self_convert else (self.token_from_pid(target_pid) if target_pid else None)
        target = self.players.get(target_token) if target_token else None

        needs_target = action_type in ("coup", "assassinate", "steal", "convert", "inquire", "disorder", "cooperate")
        if needs_target:
            if self_convert and target and target.alive:
                pass
            elif not target or not target.alive or target_token == actor_token:
                return False, "Escolha um alvo válido e vivo."
            if self._uses_factions() and not self._all_same_faction():
                if action_type in ("coup", "assassinate", "steal") and target.faction == actor.faction:
                    return False, "No modo Reformation, você não pode atacar um aliado da mesma facção!"

        # 1. Renda (Income) - inquestionável e não bloqueável
        if action_type == "income":
            actor.coins += 1
            self._log(f"💵 {actor.name} pegou Renda (+1 moeda).")
            self._advance_turn()
            return True, None

        # 2. Golpe de Estado (Coup) - inquestionável e não bloqueável
        if action_type == "coup":
            if actor.coins < coup_cost:
                return False, f"Golpe de Estado custa {coup_cost} moedas."
            actor.coins -= coup_cost
            req_role = guessed_role if (self._uses_targeted_coup() and guessed_role in self._available_role_ids()) else None
            self._log(f"💥 {actor.name} aplicou Golpe de Estado em {target.name}!" + (f" (Alvo declarado: {ROLES[req_role]['name']})" if req_role else ""))
            self._queue_loss(target_token, reason="coup", attacker_token=actor_token, targeted_role=req_role)
            return True, None

        # 3. Converter Facção (Reformation)
        if action_type == "convert":
            if not self._uses_factions():
                return False, "Conversão disponível apenas no modo Reformation/Caos."
            if self_convert:
                if actor.coins < 1:
                    return False, "Converter sua facção custa 1 moeda."
                actor.coins -= 1
                self.treasury_reserve += 1
                actor.faction = "reformist" if actor.faction == "loyalist" else "loyalist"
                self._log(f"🔄 {actor.name} converteu sua própria facção para {actor.faction.upper()}.")
            else:
                if actor.coins < 2:
                    return False, "Converter outro jogador custa 2 moedas."
                actor.coins -= 2
                self.treasury_reserve += 2
                target.faction = "reformist" if target.faction == "loyalist" else "loyalist"
                self._log(f"🔄 {actor.name} converteu {target.name} para {target.faction.upper()}.")
            self._advance_turn()
            return True, None

        # 4. Desvio do Tesouro (Embezzle - Reformation)
        if action_type == "embezzle":
            if not self._uses_factions():
                return False, "Desvio do Tesouro disponível apenas no modo Reformation/Caos."
            if self.treasury_reserve <= 0:
                return False, "A Reserva do Tesouro está vazia."
            self.pending = {
                "kind": "action",
                "action": "embezzle",
                "actor": actor_token,
                "target": None,
                "claim_role": None,
                "forbids_role": "duke",
                "blockable_by": [],
            }
            self.phase = "challenge_action"
            self._log(f"🏦 {actor.name} tenta desviar {self.treasury_reserve} moeda(s) da Reserva (alegando NÃO ter Duque)!")
            self._start_timer()
            return True, None

        # 5. Ajuda Externa (Foreign Aid) - não contestável, bloqueável por Duque/Burocrata/Especulador
        if action_type == "foreign_aid":
            block_roles = [
                role for role in ("duke", "bureaucrat", "speculator")
                if role in self._available_role_ids()
            ]
            self.pending = {
                "kind": "action",
                "action": "foreign_aid",
                "actor": actor_token,
                "target": None,
                "claim_role": None,
                "blockable_by": block_roles,
            }
            self.phase = "block_window"
            self._log(f"🤝 {actor.name} pediu Ajuda Externa (+{self._foreign_aid_amount()} moedas). Alguém bloqueia?")
            self._start_timer()
            return True, None

        # 6. Ações de Personagem (contestáveis)
        role_map = {
            "tax": ("duke", []),
            "assassinate": ("assassin", ["contessa"]),
            "steal": ("captain", ["captain", "ambassador", "inquisitor", "jester", "socialist"]),
            "exchange": ("ambassador", []),
            "inquire": ("inquisitor", []),
            "cooperate": ("bureaucrat", []),
            "gamble": ("speculator", []),
            "disorder": ("jester", ["jester"]),
            "share": ("socialist", []),
        }
        if action_type not in role_map:
            return False, "Ação desconhecida."

        claim_role, block_roles = role_map[action_type]
        if claim_role not in self._available_role_ids():
            return False, f"A ação {ROLES[claim_role]['name']} não está disponível neste modo."
        block_roles = [role for role in block_roles if role in self._available_role_ids()]
        if action_type == "assassinate":
            cost = self._assassinate_cost()
            if actor.coins < cost:
                return False, f"Assassinar custa {cost} moedas."
            actor.coins -= cost

        self.pending = {
            "kind": "action",
            "action": action_type,
            "actor": actor_token,
            "target": target_token,
            "claim_role": claim_role,
            "blockable_by": block_roles,
            "cost_paid": self._assassinate_cost() if action_type == "assassinate" else 0,
        }
        self.phase = "challenge_action"
        role_obj = ROLES[claim_role]
        alvo_txt = f" em {target.name}" if target else ""
        self._log(f"{role_obj['icon']} {actor.name} declara {role_obj['name']} ({role_obj['action_label']}){alvo_txt}.")
        self._start_timer()
        return True, None

    def pass_window(self, player_token):
        self.touch()
        if player_token not in self.players or not self.players[player_token].alive:
            return False, "Jogador inválido."

        if self.phase == "challenge_action":
            if player_token == self.pending["actor"]:
                return False, "Você não pode contestar a si mesmo."
            self.pending.setdefault("passed", set()).add(player_token)
            self._check_window_complete()
            return True, None

        if self.phase == "block_window":
            if player_token == self.pending["actor"]:
                return False, "Você não pode bloquear sua própria ação."
            if player_token in self._block_eligible_tokens():
                self.pending.setdefault("passed_block", set()).add(player_token)
                self._check_window_complete()
            return True, None

        if self.phase == "challenge_block":
            blocker = self.pending.get("blocker")
            if player_token == blocker:
                return False, "Você não pode contestar seu próprio bloqueio."
            self.pending.setdefault("passed_block_challenge", set()).add(player_token)
            self._check_window_complete()
            return True, None

        return False, "Nenhuma janela de reação aberta."

    def challenge_claim(self, challenger_token):
        self.touch()
        if challenger_token not in self.players or not self.players[challenger_token].alive:
            return False, "Jogador inválido."

        if self.phase == "challenge_action":
            actor_token = self.pending["actor"]
            if challenger_token == actor_token:
                return False, "Você não pode contestar a si mesmo."

            actor = self.players[actor_token]
            challenger = self.players[challenger_token]

            # Caso especial: Embezzle (alega NÃO ter Duque)
            if self.pending.get("action") == "embezzle":
                has_duke = actor.has_role("duke")
                if has_duke:
                    # O ator mentiu (disse não ter Duque): perde influência e o desvio falha.
                    self._log(f"⚡ {challenger.name} contestou o Desvio e {actor.name} TINHA Duque! Blefe exposto.")
                    self._queue_loss(actor_token, reason="caught_bluff", next_action="advance")
                else:
                    self._log(f"⚡ {challenger.name} contestou o Desvio, mas {actor.name} NÃO tinha Duque! {challenger.name} perde influência.")
                    self._queue_loss(challenger_token, reason="lost_challenge", next_action="resolve_embezzle")
                return True, None

            claim_role = self.pending["claim_role"]
            matching = next((c for c in actor.alive_cards if c.role_id == claim_role), None)

            if matching:
                # Ator provou que tem o personagem: substitui carta e contestador perde vida
                self.court_deck.append(matching.role_id)
                random.shuffle(self.court_deck)
                if self.court_deck:
                    matching.role_id = self.court_deck.pop()
                if self.mutator["id"] == "paranoia":
                    actor.coins += 1
                self._log(f"🛡️ {actor.name} provou {ROLES[claim_role]['name']}! {challenger.name} perdeu a contestação.")
                self._queue_loss(challenger_token, reason="lost_challenge", next_action="continue_action")
            else:
                # Ator mentiu: devolve custo de assassinato (se houver), ator perde vida e ação falha
                if self.pending.get("action") == "assassinate":
                    actor.coins += self.pending.get("cost_paid", 3)
                if self.pending.get("action") == "gamble":
                    transferred = actor.coins
                    actor.coins = 0
                    challenger.coins += transferred
                    self._log(f"📈 {challenger.name} confiscou {transferred} moeda(s) de {actor.name} após o blefe do Especulador.")
                if self.mutator["id"] == "paranoia":
                    challenger.coins += 1
                self._log(f"💥 Blefe exposto! {actor.name} não tinha {ROLES[claim_role]['name']} e perde uma influência.")
                self._queue_loss(actor_token, reason="caught_bluff", next_action="advance")
            return True, None

        if self.phase == "challenge_block":
            blocker_token = self.pending.get("blocker")
            block_role = self.pending.get("block_role")
            if not blocker_token or challenger_token == blocker_token:
                return False, "Contestação inválida."

            blocker = self.players[blocker_token]
            challenger = self.players[challenger_token]
            matching = next((c for c in blocker.alive_cards if c.role_id == block_role), None)

            if matching:
                self.court_deck.append(matching.role_id)
                random.shuffle(self.court_deck)
                if self.court_deck:
                    matching.role_id = self.court_deck.pop()
                if self.mutator["id"] == "paranoia":
                    blocker.coins += 1
                self._log(f"🛡️ {blocker.name} provou {ROLES[block_role]['name']} e bloqueou a ação! {challenger.name} perde influência.")
                self._queue_loss(challenger_token, reason="lost_block_challenge", next_action="advance")
            else:
                if self.mutator["id"] == "paranoia":
                    challenger.coins += 1
                self._log(f"💥 Bloqueio falso! {blocker.name} não tinha {ROLES[block_role]['name']} e perde influência. Ação prossegue!")
                self._queue_loss(blocker_token, reason="failed_block", next_action="resolve_action")
            return True, None

        return False, "Nada para contestar agora."

    def declare_block(self, blocker_token, block_role):
        self.touch()
        if self.phase not in ("block_window", "challenge_action"):
            return False, "Não é possível bloquear neste momento."
        if blocker_token == self.pending["actor"]:
            return False, "Você não pode bloquear sua própria ação."
        blocker = self.players.get(blocker_token)
        if not blocker or not blocker.alive:
            return False, "Jogador inválido."

        allowed = self.pending.get("blockable_by", [])
        if block_role not in allowed:
            return False, "Esse personagem não pode bloquear esta ação."

        if blocker_token not in self._block_eligible_tokens():
            if self._block_target_only():
                return False, "Apenas o alvo da ação pode bloqueá-la."
            return False, "Você não pode bloquear esta ação."

        self.pending["blocker"] = blocker_token
        self.pending["block_role"] = block_role
        self.pending["passed_block_challenge"] = set()
        self.phase = "challenge_block"
        self._log(f"🛡️ {blocker.name} bloqueia usando {ROLES[block_role]['name']}!")
        self._start_timer()
        return True, None

    def _after_action_unchallenged(self):
        if self.pending.get("blockable_by"):
            self.phase = "block_window"
            self.pending["passed_block"] = set()
            if not self._block_eligible_tokens():
                self._resolve_action_effect()
                return
            self._start_timer()
        else:
            self._resolve_action_effect()

    def _resolve_action_effect(self):
        act = self.pending["action"]
        actor = self.players[self.pending["actor"]]
        target = self.players.get(self.pending.get("target"))

        if act == "embezzle":
            gained = self.treasury_reserve
            self.treasury_reserve = 0
            actor.coins += gained
            self._log(f"🏦 {actor.name} desviou {gained} moeda(s) da Reserva do Tesouro!")
            self._advance_turn()
            return

        if act == "foreign_aid":
            amt = self._foreign_aid_amount()
            actor.coins += amt
            self._log(f"🤝 {actor.name} recebeu +{amt} moedas de Ajuda Externa.")
            self._advance_turn()
            return

        if act == "tax":
            actor.coins += 3
            self._log(f"👑 {actor.name} cobrou Taxa (+3 moedas).")
            self._advance_turn()
            return

        if act == "steal":
            if target and target.alive:
                stolen = min(2, target.coins)
                target.coins -= stolen
                actor.coins += stolen
                self._log(f"⚓ {actor.name} extorquiu {stolen} moeda(s) de {target.name}.")
            self._advance_turn()
            return

        if act == "assassinate":
            if target and target.alive:
                self._log(f"🗡️ {actor.name} executou o assassinato contra {target.name}!")
                self._queue_loss(target.token, reason="assassinate", next_action="advance")
            else:
                self._advance_turn()
            return

        if act == "exchange":
            drawn = []
            for _ in range(2):
                if self.court_deck:
                    drawn.append(InfluenceCard(self.court_deck.pop()))
            pool = actor.alive_cards + drawn
            self.phase = "exchange_choice"
            self.pending["exchange_pool"] = [c.role_id for c in pool]
            self.pending["keep_count"] = len(actor.alive_cards)
            self._start_timer()
            return

        if act == "inquire":
            if not target or not target.alive or not target.alive_cards:
                self._advance_turn()
                return
            inspected_card = random.choice(target.alive_cards)
            self.phase = "inquisitor_inspect"
            self.pending["kind"] = "inquisitor_inspect"
            self.pending["inspected_card_uid"] = inspected_card.uid
            self.pending["inspected_role"] = inspected_card.role_id
            self._start_timer()
            return

        if act == "cooperate":
            actor.coins += 3
            if target and target.alive:
                target.coins += 1
                self._log(f"📋 {actor.name} pegou +3 moedas e deu +1 a {target.name} (Cooperação).")
            else:
                self._log(f"📋 {actor.name} pegou +3 moedas (Cooperação).")
            self._advance_turn()
            return

        if act == "gamble":
            bonus = min(5, actor.coins)
            actor.coins += bonus
            self._log(f"📈 {actor.name} especulou e recebeu +{bonus} moeda(s).")
            self._advance_turn()
            return

        if act == "disorder":
            if not target or not target.alive:
                self._advance_turn()
                return
            drawn = []
            if self.court_deck:
                drawn.append(InfluenceCard(self.court_deck.pop()))
            # A carta do alvo continua na mão dele até a troca terminar (ele nunca fica sem carta).
            t_card = random.choice(target.alive_cards)
            self.pending["disorder_card_uid"] = t_card.uid
            self.pending["disorder_target"] = target.token
            pool = actor.alive_cards + drawn + [t_card]
            self.phase = "exchange_choice"
            self.pending["exchange_pool"] = [c.role_id for c in pool]
            self.pending["keep_count"] = len(actor.alive_cards)
            self._start_timer()
            return

        if act == "share":
            total_taken = 0
            for t in self.alive_tokens():
                if t != actor.token:
                    p = self.players[t]
                    if p.coins > 0:
                        p.coins -= 1
                        total_taken += 1
            actor.coins += total_taken
            self._log(f"🚩 {actor.name} partilhou e recolheu {total_taken} moeda(s) da mesa.")
            self._advance_turn()
            return

        self._advance_turn()

    def _queue_loss(self, victim_token, reason, attacker_token=None, targeted_role=None, next_action="advance"):
        victim = self.players.get(victim_token)
        if not victim or not victim.alive:
            self._run_next(next_action)
            return

        # Golpe Cirúrgico com acerto exato
        if targeted_role:
            matched = next((c for c in victim.alive_cards if c.role_id == targeted_role), None)
            if matched:
                matched.revealed = True
                self._log(f"🎯 Golpe Cirúrgico certeiro! {victim.name} perdeu {ROLES[targeted_role]['name']}.")
                alive = self.alive_tokens()
                if len(alive) <= 1:
                    self._finish_game(alive[0] if alive else None)
                else:
                    self._advance_turn()
                return
            else:
                self._log(f"💨 Golpe Cirúrgico errou! {victim.name} não tinha {ROLES[targeted_role]['name']}.")
                self._advance_turn()
                return

        if len(victim.alive_cards) == 1:
            victim.alive_cards[0].revealed = True
            self._log(f"💀 {victim.name} perdeu sua última influência e foi eliminado!")
            alive = self.alive_tokens()
            if len(alive) <= 1:
                self._finish_game(alive[0] if alive else None)
                return
            self._run_next(next_action)
            return

        self.phase = "choose_loss"
        resume_action = None
        if next_action in ("resolve_action", "resolve_embezzle", "continue_action") and self.pending:
            # Guarda a ação inteira (inclui blockable_by, claim_role etc.) para retomar depois.
            resume_action = dict(self.pending)
            for k in ("passed", "passed_block", "passed_block_challenge"):
                resume_action.pop(k, None)
        self.pending = {
            "kind": "loss",
            "victim": victim_token,
            "reason": reason,
            "next_action": next_action,
            "resume_action": resume_action,
        }
        self._start_timer()

    def choose_loss_card(self, player_token, card_uid):
        self.touch()
        if self.phase != "choose_loss" or not self.pending:
            return False, "Nenhuma perda de influência pendente."
        if player_token != self.pending["victim"]:
            return False, "Apenas o jogador afetado escolhe qual carta revelar."

        victim = self.players[player_token]
        card = next((c for c in victim.alive_cards if c.uid == card_uid), None)
        if not card:
            return False, "Carta inválida."

        card.revealed = True
        self._log(f"🃏 {victim.name} revelou {ROLES[card.role_id]['name']} e perdeu 1 influência.")

        alive = self.alive_tokens()
        if len(alive) <= 1:
            self._finish_game(alive[0] if alive else None)
            return True, None

        next_act = self.pending.get("next_action", "advance")
        if next_act in ("resolve_action", "resolve_embezzle", "continue_action") and self.pending.get("resume_action"):
            self.pending = self.pending["resume_action"]
            self._run_next(next_act)
        else:
            self._advance_turn()
        return True, None

    def resolve_inquisitor_inspection(self, player_token, force_exchange):
        self.touch()
        if self.phase != "inquisitor_inspect" or not self.pending:
            return False, "Nenhuma inspeção do Inquisidor está pendente."
        if player_token != self.pending.get("actor"):
            return False, "Apenas o Inquisidor pode decidir sobre a carta inspecionada."

        target = self.players.get(self.pending.get("target"))
        inspected_uid = self.pending.get("inspected_card_uid")
        inspected_card = next(
            (card for card in target.alive_cards if card.uid == inspected_uid), None
        ) if target else None

        if force_exchange and target and inspected_card and self.court_deck:
            old_role = inspected_card.role_id
            inspected_card.role_id = self.court_deck.pop()
            self.court_deck.append(old_role)
            random.shuffle(self.court_deck)
            self._log(f"⚖️ {self.players[player_token].name} forçou a troca de uma carta de {target.name}.")
        else:
            self._log(f"⚖️ {self.players[player_token].name} concluiu a inspeção sem trocar a carta.")

        self._advance_turn()
        return True, None

    def complete_exchange(self, player_token, kept_role_ids):
        self.touch()
        if self.phase != "exchange_choice" or not self.pending:
            return False, "Nenhuma troca em andamento."
        if player_token != self.pending["actor"]:
            return False, "Apenas o jogador ativo conclui a troca."

        actor = self.players[player_token]
        pool = list(self.pending["exchange_pool"])
        keep_count = self.pending["keep_count"]

        if not isinstance(kept_role_ids, list) or len(kept_role_ids) != keep_count:
            return False, f"Selecione exatamente {keep_count} carta(s) para manter."

        temp_pool = pool[:]
        kept_cards = []
        for r in kept_role_ids:
            if r in temp_pool:
                temp_pool.remove(r)
                kept_cards.append(InfluenceCard(r))
            else:
                return False, "Seleção de cartas inválida."

        revealed_old = [c for c in actor.cards if c.revealed]
        actor.cards = revealed_old + kept_cards

        # Desordem (Bobo da Corte): a carta do alvo é trocada por uma das cartas devolvidas.
        d_token = self.pending.get("disorder_target")
        d_uid = self.pending.get("disorder_card_uid")
        d_target = self.players.get(d_token) if d_token else None
        if d_target and temp_pool:
            d_card = next((c for c in d_target.alive_cards if c.uid == d_uid), None)
            if d_card:
                d_card.role_id = temp_pool.pop(0)
                self._log(f"🃏 {actor.name} trocou uma carta de {d_target.name} (Desordem).")

        self.court_deck.extend(temp_pool)
        random.shuffle(self.court_deck)
        if not d_target:
            self._log(f"🎭 {actor.name} concluiu a troca de cartas.")
        self._advance_turn()
        return True, None

    def tick_timer(self):
        if not self.timer_active or self.timer_remaining <= 0:
            return False
        self.timer_remaining -= 1
        if self.timer_remaining > 0:
            return False
        self.timer_active = False
        self._handle_timeout()
        return True

    def _handle_timeout(self):
        sig = (self.phase, self.turn_number, id(self.pending))
        phase = self.phase

        if phase == "turn_action" and self.turn_token:
            actor = self.players.get(self.turn_token)
            done = False
            if actor and actor.coins >= 10:
                targets = [t for t in self.alive_tokens() if t != self.turn_token]
                if self._uses_factions() and not self._all_same_faction():
                    targets = [t for t in targets if self.players[t].faction != actor.faction]
                for t in targets:
                    ok, _ = self.perform_action(self.turn_token, "coup", self.pid_of(t))
                    if ok:
                        done = True
                        break
            if not done and not (actor and actor.coins >= 10):
                done, _ = self.perform_action(self.turn_token, "income")
            if not done:
                self._log("⏱️ Tempo esgotado: turno passado.")
                self._advance_turn()
            return

        if phase in ("challenge_action", "block_window", "challenge_block"):
            if phase == "challenge_action":
                self._after_action_unchallenged()
            elif phase == "block_window":
                self._resolve_action_effect()
            else:
                blocker = self.pending.get("blocker") if self.pending else None
                name = self.players[blocker].name if blocker in self.players else "O jogador"
                self._log(f"🛡️ Bloqueio de {name} aceito! Ação cancelada.")
                self._advance_turn()
        elif phase == "choose_loss" and self.pending:
            victim = self.players.get(self.pending.get("victim"))
            if victim and victim.alive_cards:
                self.choose_loss_card(victim.token, random.choice(victim.alive_cards).uid)
        elif phase == "exchange_choice" and self.pending:
            pool = self.pending.get("exchange_pool", [])
            kc = self.pending.get("keep_count", 1)
            self.complete_exchange(self.pending["actor"], pool[:kc])
        elif phase == "inquisitor_inspect" and self.pending:
            self.resolve_inquisitor_inspection(self.pending["actor"], False)

        # Rede de segurança: se nada mudou, nunca deixa a mesa travada.
        if self.phase not in ("game_over", "lobby") and sig == (self.phase, self.turn_number, id(self.pending)):
            self._log("⏱️ Tempo esgotado: turno passado.")
            self._advance_turn()

    def maintenance(self, now=None):
        now = now or time.time()
        humans = [self.players[t] for t in self.human_tokens()]
        if not humans:
            return False
        changed = False
        host = self.players.get(self.host_token)
        if host and not host.connected and now - host.last_seen > self.HOST_GRACE_SECONDS:
            new_host = next((p for p in humans if p.connected), None)
            if new_host:
                self.host_token = new_host.token
                changed = True
        # No lobby, quem fechou a aba e não voltou em 60s sai da mesa.
        if self.phase == "lobby" and self._prune_disconnected(now, 60):
            changed = True
        return changed

    # ------------------------------------------------------------------
    # Bots e jogadores desconectados em piloto automático
    # ------------------------------------------------------------------
    AUTOPILOT_AFTER = 12  # segundos desconectado até um humano virar piloto automático

    def _is_agent(self, token, now):
        p = self.players.get(token)
        if not p:
            return False
        if p.is_bot:
            return True
        return (not p.connected) and (now - p.last_seen > self.AUTOPILOT_AFTER)

    def _revealed_count(self, role_id):
        return sum(1 for p in self.players.values() for c in p.cards if c.revealed and c.role_id == role_id)

    def _copies_in_game(self):
        return self._deck_copies(len(self.player_order))

    def _agent_certain_bluff(self, agent, role_id):
        """Com informação pública + própria mão: todas as cópias do personagem já estão à vista?"""
        mine = sum(1 for c in agent.alive_cards if c.role_id == role_id)
        return self._revealed_count(role_id) + mine >= self._copies_in_game()

    def _agent_pick_target(self, actor, hostile=True):
        cands = [self.players[t] for t in self.alive_tokens() if t != actor.token]
        if hostile and self._uses_factions() and not self._all_same_faction():
            enemies = [p for p in cands if p.faction != actor.faction]
            cands = enemies or cands
        if not cands:
            return None
        # Prefere quem está mais forte (moedas e cartas), com um pouco de aleatoriedade.
        cands.sort(key=lambda p: (p.coins + 3 * len(p.alive_cards)) + random.random() * 3, reverse=True)
        return cands[0]

    def _agent_turn(self, token):
        actor = self.players[token]
        avail = set(self._available_role_ids())
        coup_cost = self._coup_cost()
        ass_cost = self._assassinate_cost()

        if actor.coins >= 10 or (actor.coins >= coup_cost and random.random() < 0.55):
            tgt = self._agent_pick_target(actor)
            if tgt:
                guess = None
                if self._uses_targeted_coup() and tgt.cards:
                    revealed = {c.role_id for c in tgt.cards if c.revealed}
                    options = [r for r in self._available_role_ids() if r not in revealed]
                    if options and random.random() < 0.5:
                        guess = random.choice(options)
                ok, _ = self.perform_action(token, "coup", tgt.pid, guess)
                if not ok and guess:
                    ok, _ = self.perform_action(token, "coup", tgt.pid)
                if ok:
                    return True

        def w(role_id, base):
            if role_id not in avail:
                return 0
            return base * (3.0 if actor.has_role(role_id) else 0.55)

        choices = [("income", 1.0), ("foreign_aid", 1.3 if not (avail & {"duke", "bureaucrat", "speculator"}) else 0.9)]
        choices.append(("tax", w("duke", 2.0)))
        if actor.coins >= ass_cost:
            choices.append(("assassinate", w("assassin", 2.0)))
        if any(p.coins >= 2 for p in self.players.values() if p.token != token and p.alive):
            choices.append(("steal", w("captain", 1.8)))
        choices.append(("exchange", w("ambassador", 1.0)))
        choices.append(("inquire", w("inquisitor", 1.0)))
        choices.append(("cooperate", w("bureaucrat", 1.0)))
        choices.append(("gamble", w("speculator", 1.2) if actor.coins >= 1 else 0))
        choices.append(("disorder", w("jester", 0.8)))
        choices.append(("share", w("socialist", 1.0)))
        if self._uses_factions():
            if self.treasury_reserve >= 3:
                choices.append(("embezzle", 1.2 if not actor.has_role("duke") else 0.2))
        choices = [(a, wt) for a, wt in choices if wt > 0]

        for _ in range(6):
            total = sum(wt for _, wt in choices)
            r = random.random() * total
            acc = 0
            pick = choices[0][0]
            for a, wt in choices:
                acc += wt
                if r <= acc:
                    pick = a
                    break
            target_pid = None
            if pick in ("assassinate", "steal", "inquire", "disorder", "cooperate"):
                tgt = self._agent_pick_target(actor, hostile=pick in ("assassinate", "steal"))
                if pick == "steal":
                    rich = [self.players[t] for t in self.alive_tokens() if t != token and self.players[t].coins >= 2]
                    if self._uses_factions() and not self._all_same_faction():
                        rich = [p for p in rich if p.faction != actor.faction] or rich
                    tgt = random.choice(rich) if rich else tgt
                if not tgt:
                    continue
                target_pid = tgt.pid
            ok, _ = self.perform_action(token, pick, target_pid)
            if ok:
                return True
            choices = [(a, wt) for a, wt in choices if a != pick] or [("income", 1.0)]
        ok, _ = self.perform_action(token, "income")
        return ok

    def _agent_react(self, token):
        """Decide (contestar / bloquear / passar) para UM agente que ainda precisa responder."""
        agent = self.players[token]
        pend = self.pending
        phase = self.phase

        if phase == "challenge_action":
            claim = pend.get("claim_role")
            if pend.get("action") == "embezzle":
                if self._revealed_count("duke") >= self._copies_in_game():
                    return self.challenge_claim(token)[0]
                return self.pass_window(token)[0] if random.random() < 0.9 else self.challenge_claim(token)[0]
            if claim:
                if self._agent_certain_bluff(agent, claim):
                    return self.challenge_claim(token)[0]
                # Quando a ação ameaça o próprio agente, contesta mais.
                at_risk = pend.get("target") == token and pend.get("action") in ("assassinate", "steal", "disorder")
                p = 0.22 if at_risk else 0.08
                if agent.coins >= 7 and pend.get("action") == "tax":
                    p = 0.15
                if random.random() < p:
                    return self.challenge_claim(token)[0]
            # Bloqueio direto (alvo de Assassinar/Extorquir/Desordem)
            if pend.get("blockable_by") and token in self._block_eligible_tokens():
                role = self._agent_pick_block_role(agent, pend, bluff_ok=False)
                if role:
                    return self.declare_block(token, role)[0]
            return self.pass_window(token)[0]

        if phase == "block_window":
            role = self._agent_pick_block_role(agent, pend, bluff_ok=True)
            if role:
                return self.declare_block(token, role)[0]
            return self.pass_window(token)[0]

        if phase == "challenge_block":
            role = pend.get("block_role")
            if role and self._agent_certain_bluff(agent, role):
                return self.challenge_claim(token)[0]
            p = 0.25 if pend.get("actor") == token else 0.07
            if random.random() < p:
                return self.challenge_claim(token)[0]
            return self.pass_window(token)[0]
        return False

    def _agent_pick_block_role(self, agent, pend, bluff_ok=True):
        roles = [r for r in pend.get("blockable_by", [])]
        if not roles or agent.token not in self._block_eligible_tokens():
            return None
        owned = [r for r in roles if agent.has_role(r)]
        if owned:
            return random.choice(owned)
        if not bluff_ok:
            return None
        usable = [r for r in roles if not self._agent_certain_bluff(agent, r)]
        if not usable:
            return None
        action = pend.get("action")
        danger = pend.get("target") == agent.token
        if action == "assassinate" and danger:
            p = 0.45 if len(agent.alive_cards) == 1 else 0.15
        elif action in ("steal", "disorder") and danger:
            p = 0.12
        elif action == "foreign_aid":
            p = 0.08
        else:
            p = 0.0
        return random.choice(usable) if random.random() < p else None

    def agent_step(self, now=None):
        """Faz no máximo UMA jogada de bot/piloto automático por chamada, com ritmo humano."""
        now = now or time.time()
        if self.phase in ("lobby", "game_over"):
            return False

        agent_tokens = [t for t in self.player_order if self._is_agent(t, now)]
        if not agent_tokens:
            return False

        passed_sizes = 0
        if self.pending:
            passed_sizes = sum(len(self.pending.get(k, ())) for k in ("passed", "passed_block", "passed_block_challenge"))
        sig = (self.phase, self.turn_number, self.logs[0]["id"] if self.logs else None, passed_sizes)
        if sig != self._agent_sig:
            self._agent_sig = sig
            self._agent_ready_at = now + random.uniform(1.1, 2.4)
            return False
        if now < self._agent_ready_at:
            return False

        actor_token = None
        phase = self.phase
        if phase == "turn_action":
            if self.turn_token in agent_tokens:
                actor_token = self.turn_token
        elif phase in ("challenge_action", "block_window", "challenge_block"):
            waiting = [t for t in self._awaiting_tokens() if t in agent_tokens]
            if waiting:
                actor_token = random.choice(waiting)
        elif phase == "choose_loss" and self.pending:
            if self.pending.get("victim") in agent_tokens:
                actor_token = self.pending["victim"]
        elif phase in ("exchange_choice", "inquisitor_inspect") and self.pending:
            if self.pending.get("actor") in agent_tokens:
                actor_token = self.pending["actor"]
        if not actor_token:
            return False

        ok = False
        try:
            if phase == "turn_action":
                ok = self._agent_turn(actor_token)
            elif phase in ("challenge_action", "block_window", "challenge_block"):
                ok = self._agent_react(actor_token)
            elif phase == "choose_loss":
                v = self.players[actor_token]
                # Revela a carta de menor valor estratégico: aleatória entre as vivas.
                ok = self.choose_loss_card(actor_token, random.choice(v.alive_cards).uid)[0]
            elif phase == "exchange_choice":
                pool = list(self.pending["exchange_pool"])
                kc = self.pending["keep_count"]
                random.shuffle(pool)
                # Prefere manter personagens distintos.
                keep = []
                for r in pool:
                    if r not in keep and len(keep) < kc:
                        keep.append(r)
                for r in pool:
                    if len(keep) >= kc:
                        break
                    if keep.count(r) < pool.count(r):
                        keep.append(r)
                ok = self.complete_exchange(actor_token, keep[:kc])[0]
            elif phase == "inquisitor_inspect":
                ok = self.resolve_inquisitor_inspection(actor_token, random.random() < 0.5)[0]
        except Exception:
            ok = False
        if not ok:
            # Nunca deixa o agente travar a mesa: empurra um "passar" ou deixa o timer agir.
            if phase in ("challenge_action", "block_window", "challenge_block"):
                self.pass_window(actor_token)
        self._agent_sig = None
        return True

    def reset_to_lobby(self, requester_token):
        if requester_token != self.host_token:
            return False, "Apenas o anfitrião pode voltar ao Lobby."
        self.phase = "lobby"
        self.timer_active = False
        self.timer_remaining = 0
        self.pending = None
        self.winner_info = None
        self.turn_token = None
        self._agent_sig = None
        self._prune_disconnected(time.time(), 5)
        return True, None

    def get_state_for_player(self, viewer_token):
        viewer = self.players.get(viewer_token)
        players_public = [
            self.players[t].to_public(
                is_host=(t == self.host_token),
                is_turn=(t == self.turn_token and self.phase != "game_over"),
            )
            for t in self.player_order
            if t in self.players
        ]

        my_cards = [c.to_public(owner_view=True) for c in viewer.cards] if viewer else []
        pending_public = None
        if self.pending:
            pending_public = {
                k: v for k, v in self.pending.items()
                if k not in (
                    "passed", "passed_block", "passed_block_challenge",
                    "resume_action", "inspected_card_uid",
                )
            }
            if "actor" in pending_public:
                pending_public["actor_id"] = self.pid_of(pending_public["actor"])
                pending_public["actor_name"] = self.players[pending_public["actor"]].name if pending_public["actor"] in self.players else ""
            if "target" in pending_public and pending_public["target"]:
                pending_public["target_id"] = self.pid_of(pending_public["target"])
                pending_public["target_name"] = self.players[pending_public["target"]].name if pending_public["target"] in self.players else ""
            if "victim" in pending_public and pending_public["victim"]:
                pending_public["victim_id"] = self.pid_of(pending_public["victim"])
                pending_public["victim_name"] = self.players[pending_public["victim"]].name if pending_public["victim"] in self.players else ""
            if "blocker" in pending_public and pending_public["blocker"]:
                pending_public["blocker_id"] = self.pid_of(pending_public["blocker"])
                pending_public["blocker_name"] = self.players[pending_public["blocker"]].name if pending_public["blocker"] in self.players else ""

            if viewer_token != self.pending.get("actor"):
                pending_public.pop("exchange_pool", None)
                pending_public.pop("inspected_role", None)

            # Tokens autorizam reconexão e nunca devem sair no estado público.
            for key in ("actor", "target", "victim", "blocker", "disorder_target", "disorder_card_uid"):
                pending_public.pop(key, None)

            awaiting = self._awaiting_tokens()
            pending_public["waiting_on"] = [self.players[t].name for t in awaiting if t in self.players]
            pending_public["block_target_only"] = self._block_target_only()

        return {
            "room_code": self.code,
            "phase": self.phase,
            "turn_number": self.turn_number,
            "match_seed": self.match_seed,
            "mutator": self.mutator,
            "config": self.config,
            "players": players_public,
            "host_id": self.pid_of(self.host_token),
            "turn_id": self.pid_of(self.turn_token),
            "deck_count": len(self.court_deck),
            "treasury_reserve": self.treasury_reserve,
            "uses_factions": self._uses_factions(),
            "uses_targeted_coup": self._uses_targeted_coup(),
            "available_roles": self._available_role_ids(),
            "coup_cost": self._coup_cost(),
            "assassinate_cost": self._assassinate_cost(),
            "foreign_aid_amount": self._foreign_aid_amount(),
            "pending": pending_public,
            "logs": self.logs,
            "winner": self.winner_info,
            "timer_remaining": self.timer_remaining,
            "timer_active": self.timer_active,
            "me": {
                "id": viewer.pid if viewer else None,
                "name": viewer.name if viewer else None,
                "avatar": viewer.avatar if viewer else None,
                "coins": viewer.coins if viewer else 0,
                "faction": viewer.faction if viewer else "loyalist",
                "alive": viewer.alive if viewer else False,
                "cards": my_cards,
                "is_host": (viewer_token == self.host_token),
                "is_turn": (viewer_token == self.turn_token and self.phase != "game_over"),
                # Ainda preciso responder à janela atual (contestar / bloquear / passar)?
                "can_react": bool(viewer and viewer.alive and viewer_token in self._awaiting_tokens()),
                # Posso declarar um bloqueio agora?
                "can_block": bool(
                    viewer and viewer.alive and self.pending
                    and self.phase in ("block_window", "challenge_action")
                    and viewer_token in self._block_eligible_tokens()
                    and viewer_token in self._awaiting_tokens()
                ),
            },
        }

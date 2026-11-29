# -*- coding: utf-8 -*-
"""
Servidor Flask + Flask-SocketIO para COUP: Cyber Conspiracy (2 a 10 jogadores).
"""

import functools
import os
import secrets
import threading
import time

from flask import Flask, jsonify, render_template
from flask_socketio import SocketIO, emit, join_room, leave_room
from werkzeug.middleware.proxy_fix import ProxyFix

from coup_data import AVATARS, GAME_MODES, MUTATORS, ROLES
from coup_engine import CoupPlayer, CoupRoom, generate_room_code

ASYNC_MODE = "threading"

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
# Sempre revalida CSS/JS: depois de cada deploy ninguém fica com script antigo em cache.
app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0

_origins = os.environ.get("ALLOWED_ORIGINS", "*").strip()
if not _origins or _origins == "*":
    ALLOWED_ORIGINS = "*"
else:
    ALLOWED_ORIGINS = [o.strip() for o in _origins.split(",") if o.strip()]

socketio = SocketIO(
    app,
    async_mode=ASYNC_MODE,
    cors_allowed_origins=ALLOWED_ORIGINS,
    ping_timeout=60,
    ping_interval=25,
)

# ProxyFix precisa ficar por fora do middleware Socket.IO para que também veja
# os handshakes WebSocket encaminhados pelo proxy HTTPS do Render.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

rooms = {}
sid_to_session = {}
state_lock = threading.RLock()
timer_task_started = False


def safe_handler(fn):
    """Evita que uma exceção num evento Socket.IO passe em silêncio: loga e avisa o jogador."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception:
            app.logger.exception("Erro no evento %s", fn.__name__)
            try:
                emit("error_msg", {"message": "Erro interno do servidor. Tente novamente."})
            except Exception:
                pass

    return wrapper


def broadcast_room_state(room_code):
    with state_lock:
        room = rooms.get(room_code)
        if not room:
            return
        payloads = []
        for token, player in list(room.players.items()):
            if player.connected and player.sid and not player.is_bot:
                payloads.append((player.sid, room.get_state_for_player(token)))

    for sid, state in payloads:
        socketio.emit("room_state", state, to=sid)


def cleanup_old_sids_for_token(room_code, token, current_sid):
    with state_lock:
        stale_sids = [
            sid
            for sid, sess in list(sid_to_session.items())
            if sid != current_sid and sess["room_code"] == room_code and sess["token"] == token
        ]
        for old_sid in stale_sids:
            sid_to_session.pop(old_sid, None)
    for old_sid in stale_sids:
        try:
            leave_room(room_code, sid=old_sid)
        except Exception:
            pass


def detach_current_sid_from_other_room(current_sid, target_room_code=None):
    old_code = None
    with state_lock:
        prev = sid_to_session.get(current_sid)
        if prev and prev["room_code"] != target_room_code:
            old_code = prev["room_code"]
            sid_to_session.pop(current_sid, None)
            old_room = rooms.get(old_code)
            if old_room:
                old_room.disconnect_player(current_sid)
    if old_code:
        try:
            leave_room(old_code, sid=current_sid)
        except Exception:
            pass
        broadcast_room_state(old_code)


def cleanup_sessions_for_deleted_room(room_code):
    with state_lock:
        stale = [sid for sid, sess in list(sid_to_session.items()) if sess["room_code"] == room_code]
        for sid in stale:
            sid_to_session.pop(sid, None)


def background_timer_loop():
    while True:
        socketio.sleep(1)
        try:
            now = time.time()
            to_delete = []
            rooms_to_broadcast = []
            ticks_to_emit = []

            with state_lock:
                for code, room in list(rooms.items()):
                    if not room.human_tokens() or (now - room.last_activity > 7200):
                        to_delete.append(code)
                        continue
                    if room.maintenance(now):
                        rooms_to_broadcast.append(code)
                    if room.agent_step(now):
                        rooms_to_broadcast.append(code)
                    if room.timer_active:
                        changed = room.tick_timer()
                        if changed:
                            rooms_to_broadcast.append(code)
                        else:
                            ticks_to_emit.append(
                                (code, {"remaining": room.timer_remaining, "active": room.timer_active})
                            )

                for code in to_delete:
                    rooms.pop(code, None)
                    cleanup_sessions_for_deleted_room(code)

            for code in dict.fromkeys(rooms_to_broadcast):
                broadcast_room_state(code)
            for code, payload in ticks_to_emit:
                socketio.emit("timer_tick", payload, to=code)
        except Exception:
            app.logger.exception("Erro no background_timer_loop")


def ensure_timer_started():
    global timer_task_started
    with state_lock:
        if not timer_task_started:
            timer_task_started = True
            socketio.start_background_task(background_timer_loop)


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/meta")
def api_meta():
    return jsonify(
        {
            "roles": ROLES,
            "game_modes": GAME_MODES,
            "mutators": MUTATORS,
            "avatars": AVATARS,
        }
    )


@app.route("/health")
def health():
    with state_lock:
        active_rooms = len(rooms)
    return jsonify({"status": "ok", "active_rooms": active_rooms, "async_mode": ASYNC_MODE})


@socketio.on("connect")
def handle_connect():
    ensure_timer_started()


@socketio.on("create_room")
@safe_handler
def handle_create_room(data):
    ensure_timer_started()
    from flask import request as sock_request
    try:
        data = data if isinstance(data, dict) else {}
        name = str(data.get("name") or "Comandante").strip()[:18] or "Comandante"
        avatar = data.get("avatar") or "🕶️"
        token = data.get("token")
        if token is not None:
            token = str(token)[:64]
        sid = sock_request.sid
        detach_current_sid_from_other_room(sid)

        with state_lock:
            code = generate_room_code(rooms.keys())
            host = CoupPlayer(name=name, sid=sid, avatar=avatar, token=token)
            room = CoupRoom(code=code, host_player=host)
            rooms[code] = room
            sid_to_session[sid] = {"room_code": code, "token": host.token}

        join_room(code)
        emit("joined_success", {"room_code": code, "token": host.token})
        broadcast_room_state(code)
        app.logger.info("Sala %s criada por SID %s", code, sid)
    except Exception:
        app.logger.exception("Falha ao criar sala")
        emit("error_msg", {"message": "Não foi possível criar a sala. Tente novamente."})


@socketio.on("join_room_request")
@safe_handler
def handle_join_room(data):
    ensure_timer_started()
    from flask import request as sock_request
    data = data if isinstance(data, dict) else {}
    code = str(data.get("room_code") or "").strip().upper()[:6]
    name = str(data.get("name") or "Agente").strip()[:18] or "Agente"
    avatar = data.get("avatar")
    token = data.get("token")
    if token is not None:
        token = str(token)[:64]
    auto_reconnect = bool(data.get("auto_reconnect", False))

    with state_lock:
        target_exists = code in rooms
    if target_exists:
        # Só sai da sala anterior se a nova realmente existe.
        detach_current_sid_from_other_room(sock_request.sid, target_room_code=code)

    with state_lock:
        room = rooms.get(code)
        if not room:
            if auto_reconnect:
                emit("session_expired", {"room_code": code})
            else:
                emit("error_msg", {"message": f"Sala '{code}' não encontrada."})
            return

        player, reconnected, err = room.add_player(name=name, sid=sock_request.sid, avatar=avatar, token=token)
        if err:
            if auto_reconnect:
                emit("session_expired", {"room_code": code})
            else:
                emit("error_msg", {"message": err})
            return

        sid_to_session[sock_request.sid] = {"room_code": code, "token": player.token}
        p_token, p_av, p_name = player.token, player.avatar, player.name

    cleanup_old_sids_for_token(code, p_token, sock_request.sid)
    join_room(code)
    emit("joined_success", {"room_code": code, "token": p_token, "reconnected": reconnected})
    if not reconnected:
        socketio.emit("toast", {"message": f"{p_av} {p_name} entrou na operação!"}, to=code)
    broadcast_room_state(code)


@socketio.on("add_bot")
@safe_handler
def handle_add_bot():
    from flask import request as sock_request
    with state_lock:
        sess = sid_to_session.get(sock_request.sid)
        if not sess:
            return
        code = sess["room_code"]
        room = rooms.get(code)
        if not room:
            return
        ok, err = room.add_bot(sess["token"])
    if not ok:
        emit("error_msg", {"message": err})
        return
    broadcast_room_state(code)


@socketio.on("leave_room_request")
@safe_handler
def handle_leave_room():
    from flask import request as sock_request
    with state_lock:
        sess = sid_to_session.pop(sock_request.sid, None)
        if not sess:
            return
        code, token = sess["room_code"], sess["token"]
        room = rooms.get(code)
        pname = "Um agente"
        room_deleted = False
        if room:
            p = room.players.get(token)
            if p:
                pname = f"{p.avatar} {p.name}"
            room.remove_player(token)
            if not room.human_tokens():
                rooms.pop(code, None)
                cleanup_sessions_for_deleted_room(code)
                room_deleted = True

    leave_room(code)
    if not room_deleted:
        socketio.emit("toast", {"message": f"{pname} deixou a sala."}, to=code)
        broadcast_room_state(code)


@socketio.on("disconnect")
@safe_handler
def handle_disconnect():
    from flask import request as sock_request
    code = None
    with state_lock:
        sess = sid_to_session.pop(sock_request.sid, None)
        if sess:
            code = sess["room_code"]
            room = rooms.get(code)
            if room:
                room.disconnect_player(sock_request.sid)
    if code:
        broadcast_room_state(code)


@socketio.on("update_config")
@safe_handler
def handle_update_config(data):
    from flask import request as sock_request
    with state_lock:
        sess = sid_to_session.get(sock_request.sid)
        if not sess:
            return
        code = sess["room_code"]
        room = rooms.get(code)
        if not room:
            return
        ok, err = room.update_config(sess["token"], data if isinstance(data, dict) else {})
    if not ok:
        emit("error_msg", {"message": err})
        return
    broadcast_room_state(code)


@socketio.on("start_game")
@safe_handler
def handle_start_game():
    from flask import request as sock_request
    with state_lock:
        sess = sid_to_session.get(sock_request.sid)
        if not sess:
            return
        code = sess["room_code"]
        room = rooms.get(code)
        if not room:
            return
        ok, err = room.start_game(sess["token"])
    if not ok:
        emit("error_msg", {"message": err})
        return
    socketio.emit("sound_cue", {"sound": "start"}, to=code)
    broadcast_room_state(code)


@socketio.on("perform_action")
@safe_handler
def handle_perform_action(data):
    from flask import request as sock_request
    data = data if isinstance(data, dict) else {}
    with state_lock:
        sess = sid_to_session.get(sock_request.sid)
        if not sess:
            return
        code = sess["room_code"]
        room = rooms.get(code)
        if not room:
            return
        ok, err = room.perform_action(
            sess["token"],
            data.get("action_type"),
            target_pid=data.get("target_pid"),
            guessed_role=data.get("guessed_role"),
        )
    if not ok:
        emit("error_msg", {"message": err})
        return
    socketio.emit("sound_cue", {"sound": "card"}, to=code)
    broadcast_room_state(code)


@socketio.on("pass_window")
@safe_handler
def handle_pass_window():
    from flask import request as sock_request
    with state_lock:
        sess = sid_to_session.get(sock_request.sid)
        if not sess:
            return
        code = sess["room_code"]
        room = rooms.get(code)
        if not room:
            return
        ok, err = room.pass_window(sess["token"])
    if not ok:
        emit("error_msg", {"message": err})
        return
    broadcast_room_state(code)


@socketio.on("challenge_claim")
@safe_handler
def handle_challenge_claim():
    from flask import request as sock_request
    with state_lock:
        sess = sid_to_session.get(sock_request.sid)
        if not sess:
            return
        code = sess["room_code"]
        room = rooms.get(code)
        if not room:
            return
        ok, err = room.challenge_claim(sess["token"])
    if not ok:
        emit("error_msg", {"message": err})
        return
    socketio.emit("sound_cue", {"sound": "reveal"}, to=code)
    broadcast_room_state(code)


@socketio.on("declare_block")
@safe_handler
def handle_declare_block(data):
    from flask import request as sock_request
    data = data if isinstance(data, dict) else {}
    with state_lock:
        sess = sid_to_session.get(sock_request.sid)
        if not sess:
            return
        code = sess["room_code"]
        room = rooms.get(code)
        if not room:
            return
        ok, err = room.declare_block(sess["token"], data.get("block_role"))
    if not ok:
        emit("error_msg", {"message": err})
        return
    socketio.emit("sound_cue", {"sound": "card"}, to=code)
    broadcast_room_state(code)


@socketio.on("choose_loss_card")
@safe_handler
def handle_choose_loss_card(data):
    from flask import request as sock_request
    data = data if isinstance(data, dict) else {}
    with state_lock:
        sess = sid_to_session.get(sock_request.sid)
        if not sess:
            return
        code = sess["room_code"]
        room = rooms.get(code)
        if not room:
            return
        ok, err = room.choose_loss_card(sess["token"], data.get("card_uid"))
    if not ok:
        emit("error_msg", {"message": err})
        return
    socketio.emit("sound_cue", {"sound": "reveal"}, to=code)
    broadcast_room_state(code)


@socketio.on("complete_exchange")
@safe_handler
def handle_complete_exchange(data):
    from flask import request as sock_request
    data = data if isinstance(data, dict) else {}
    with state_lock:
        sess = sid_to_session.get(sock_request.sid)
        if not sess:
            return
        code = sess["room_code"]
        room = rooms.get(code)
        if not room:
            return
        ok, err = room.complete_exchange(sess["token"], data.get("kept_role_ids", []))
    if not ok:
        emit("error_msg", {"message": err})
        return
    broadcast_room_state(code)


@socketio.on("inquisitor_choice")
@safe_handler
def handle_inquisitor_choice(data):
    from flask import request as sock_request
    data = data if isinstance(data, dict) else {}
    with state_lock:
        sess = sid_to_session.get(sock_request.sid)
        if not sess:
            return
        code = sess["room_code"]
        room = rooms.get(code)
        if not room:
            return
        ok, err = room.resolve_inquisitor_inspection(
            sess["token"], bool(data.get("force_exchange", False))
        )
    if not ok:
        emit("error_msg", {"message": err})
        return
    broadcast_room_state(code)


@socketio.on("return_lobby")
@safe_handler
def handle_return_lobby():
    from flask import request as sock_request
    with state_lock:
        sess = sid_to_session.get(sock_request.sid)
        if not sess:
            return
        code = sess["room_code"]
        room = rooms.get(code)
        if not room:
            return
        ok, err = room.reset_to_lobby(sess["token"])
    if not ok:
        emit("error_msg", {"message": err})
        return
    broadcast_room_state(code)


@socketio.on("send_reaction")
@safe_handler
def handle_reaction(data):
    from flask import request as sock_request
    with state_lock:
        sess = sid_to_session.get(sock_request.sid)
        if not sess:
            return
        code = sess["room_code"]
        room = rooms.get(code)
        if not room:
            return
        emoji = str((data if isinstance(data, dict) else {}).get("emoji", "👀"))[:4]
        p = room.players.get(sess["token"])
        sender = p.name if p else ""
    socketio.emit("floating_reaction", {"emoji": emoji, "sender": sender}, to=code)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    debug = os.environ.get("FLASK_DEBUG", "false").lower() == "true"
    socketio.run(app, host="0.0.0.0", port=port, debug=debug, allow_unsafe_werkzeug=True)

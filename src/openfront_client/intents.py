"""Ergonomic intent builders. Each returns a plain dict ready for
{"type": "intent", "intent": ...}. Troop-bearing builders mirror
Transport.isSendableTroops: invalid troops (non-finite or < 0) raise
ValueError here so callers drop the intent instead of getting kicked.
"""
from __future__ import annotations

from .zbin_codec import ZbEncodeError, is_sendable_troops


def _troops(v, allow_none=False):
    if v is None and allow_none:
        return None
    if not is_sendable_troops(v):
        raise ZbEncodeError(f"invalid troops (dropped, Transport.isSendableTroops): {v!r}")
    return float(v)


def _tile(v):
    if isinstance(v, bool) or not isinstance(v, int) or v < 0:
        raise ZbEncodeError(f"invalid tile: {v!r}")
    return v


def spawn(tile):
    return {"type": "spawn", "tile": _tile(tile)}


def attack(target_id, troops=None):
    return {"type": "attack", "targetID": target_id, "troops": _troops(troops, allow_none=True) if troops is not None else None}


def cancel_attack(attack_id):
    return {"type": "cancel_attack", "attackID": str(attack_id)}


def boat_attack(troops, dst):
    return {"type": "boat", "troops": _troops(troops), "dst": _tile(dst)}


def cancel_boat(unit_id):
    return {"type": "cancel_boat", "unitID": int(unit_id)}


def alliance_request(recipient):
    return {"type": "allianceRequest", "recipient": recipient}


def alliance_reject(requestor):
    return {"type": "allianceReject", "requestor": requestor}


def break_alliance(recipient):
    return {"type": "breakAlliance", "recipient": recipient}


def alliance_extension(recipient):
    return {"type": "allianceExtension", "recipient": recipient}


def target_player(target):
    return {"type": "targetPlayer", "target": target}


def emoji(recipient, emoji_index):
    if isinstance(emoji_index, bool) or not isinstance(emoji_index, int) or not (0 <= emoji_index <= 59):
        raise ZbEncodeError(f"invalid emoji index: {emoji_index!r}")
    return {"type": "emoji", "recipient": recipient, "emoji": emoji_index}


def donate_gold(recipient, gold=None):
    return {"type": "donate_gold", "recipient": recipient,
            "gold": _troops(gold, allow_none=True) if gold is not None else None}


def donate_troops(recipient, troops=None):
    return {"type": "donate_troops", "recipient": recipient,
            "troops": _troops(troops, allow_none=True) if troops is not None else None}


def build_unit(unit, tile, rocket_direction_up=None, amount=None, allow_betrayal=None):
    d = {"type": "build_unit", "unit": unit, "tile": _tile(tile)}
    if rocket_direction_up is not None:
        d["rocketDirectionUp"] = bool(rocket_direction_up)
    if amount is not None:
        d["amount"] = int(amount)
    if allow_betrayal is not None:
        d["allowBetrayal"] = bool(allow_betrayal)
    return d


def upgrade_structure(unit, unit_id, amount=None):
    d = {"type": "upgrade_structure", "unit": unit, "unitId": int(unit_id)}
    if amount is not None:
        d["amount"] = int(amount)
    return d


def embargo(target_id, action):
    if action not in ("start", "stop"):
        raise ZbEncodeError(f"invalid embargo action: {action!r}")
    return {"type": "embargo", "targetID": target_id, "action": action}


def embargo_all(action):
    if action not in ("start", "stop"):
        raise ZbEncodeError(f"invalid embargo action: {action!r}")
    return {"type": "embargo_all", "action": action}


def move_warship(unit_ids, tile):
    return {"type": "move_warship", "unitIds": [int(x) for x in unit_ids], "tile": _tile(tile)}


def quick_chat(recipient, key, target=None):
    d = {"type": "quick_chat", "recipient": recipient, "quickChatKey": key}
    if target is not None:
        d["target"] = target
    return d


def delete_unit(unit_id):
    return {"type": "delete_unit", "unitId": int(unit_id)}


def kick_player(target_client_id=None, target_public_id=None):
    d = {"type": "kick_player"}
    if target_client_id is not None:
        d["targetClientID"] = target_client_id
    if target_public_id is not None:
        d["targetPublicID"] = target_public_id
    return d


def toggle_pause(paused=False):
    return {"type": "toggle_pause", "paused": bool(paused)}


def update_game_config(patch):
    return {"type": "update_game_config", "config": patch}


def toggle_game_start_timer():
    return {"type": "toggle_game_start_timer"}


def set_lobby_scenario(scenario):
    return {"type": "set_lobby_scenario", "scenario": scenario}


def crowd_control(effect, seed, stop=None, duration_sec=None):
    d = {"type": "crowd_control", "effect": effect, "seed": int(seed)}
    if stop is not None:
        d["stop"] = bool(stop)
    if duration_sec is not None:
        d["durationSec"] = int(duration_sec)
    return d


def set_lobby_map(custom_map):
    return {"type": "set_lobby_map", "customMap": custom_map}

DEBATER_SCHEMA = {
    "type": "object",
    "properties": {
        "stance": {"type": "string", "enum": ["long", "short", "flat"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "argument": {"type": "string"},
    },
    "required": ["stance", "confidence", "argument"],
    "additionalProperties": False,
}

RISK_SCHEMA = {
    "type": "object",
    "properties": {
        "stop_loss_long": {"type": "number"},
        "take_profit_long": {"type": "number"},
        "stop_loss_short": {"type": "number"},
        "take_profit_short": {"type": "number"},
        "notes": {"type": "string"},
    },
    "required": ["stop_loss_long", "take_profit_long", "stop_loss_short", "take_profit_short", "notes"],
    "additionalProperties": False,
}

DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["long", "short", "flat"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "stop_loss": {"type": ["number", "null"]},
        "take_profit": {"type": ["number", "null"]},
        "horizon_hours": {"type": "integer", "minimum": 1, "maximum": 24},
        "key_reasons": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
        "invalidation": {"type": "string"},
    },
    "required": ["action", "confidence", "stop_loss", "take_profit", "horizon_hours", "key_reasons",
                 "invalidation"],
    "additionalProperties": False,
}

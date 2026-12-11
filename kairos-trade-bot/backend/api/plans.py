import os


def enforce_plan(plan: str, mode: str, key_mode: str, confirm_live: bool = False) -> None:
    if plan not in ("demo", "pro", "elite"):
        raise ValueError("account plan is invalid")
    if mode not in ("demo", "live"):
        raise ValueError("mode must be demo or live")
    if mode == "live":
        if plan == "demo":
            raise ValueError("demo plan can only use demo mode and demo exchange keys")
        if plan not in ("pro", "elite"):
            raise ValueError("live trading requires a Pro or Elite plan")
        if os.getenv("ALLOW_LIVE", "false").lower() not in ("1", "true", "yes"):
            raise ValueError("live trading is disabled on this server")
        if not confirm_live:
            raise ValueError("explicit live trading confirmation is required")
    if key_mode != mode:
        raise ValueError("settings mode must match the exchange key mode")

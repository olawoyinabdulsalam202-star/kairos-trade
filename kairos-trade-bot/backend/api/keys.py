from __future__ import annotations


class PermissionCheckError(ValueError):
    """The exchange did not prove that a key is safe for trading-only use."""


def _withdrawal_enabled(value: object) -> bool:
    if isinstance(value, dict):
        return any(("withdraw" in str(key).lower() and flag is True) or _withdrawal_enabled(flag)
                   for key, flag in value.items())
    if isinstance(value, (list, tuple, set)):
        return any(_withdrawal_enabled(item) for item in value)
    return isinstance(value, str) and "withdraw" in value.lower()


def verify_binance_permissions(details: object) -> None:
    if not isinstance(details, dict):
        raise PermissionCheckError("exchange permissions could not be confirmed")
    if _withdrawal_enabled(details):
        raise PermissionCheckError("withdrawal permission is not allowed")
    if details.get("enableWithdrawals") is not False:
        raise PermissionCheckError("exchange permissions could not be confirmed")
    if details.get("enableInternalTransfer") is not False:
        raise PermissionCheckError("non-trading transfer permission is not allowed")
    if details.get("permitsUniversalTransfer") is not False:
        raise PermissionCheckError("non-trading transfer permission is not allowed")
    if details.get("enableReading") is not True:
        raise PermissionCheckError("read permission could not be confirmed")
    if details.get("enableSpotAndMarginTrading") is not True:
        raise PermissionCheckError("spot trading permission could not be confirmed")


def verify_bybit_permissions(details: object) -> None:
    if not isinstance(details, dict):
        raise PermissionCheckError("exchange permissions could not be confirmed")
    if _withdrawal_enabled(details):
        raise PermissionCheckError("withdrawal permission is not allowed")
    result = details.get("result")
    if not isinstance(result, dict):
        raise PermissionCheckError("exchange permissions could not be confirmed")
    read_only = result.get("readOnly")
    if not isinstance(read_only, (bool, int)) or read_only not in (False, 0):
        raise PermissionCheckError("exchange key must have read/write access")
    permissions = result.get("permissions")
    if not isinstance(permissions, dict):
        raise PermissionCheckError("exchange permissions could not be confirmed")

    trading_scopes = {"contracttrade", "spot", "options", "derivatives", "copytrading", "blocktrade"}
    # Bybit adds permission groups over time. The query-api response includes
    # groups such as Earn, FiatP2P, BitCard, ByXPost and Compliance. Empty
    # groups grant nothing; any non-empty non-trading group remains rejected.
    active = False
    spot_trading = False
    for scope, grants in permissions.items():
        if not isinstance(scope, str):
            raise PermissionCheckError("exchange permissions could not be confirmed")
        if not isinstance(grants, list) or any(not isinstance(grant, str) for grant in grants):
            raise PermissionCheckError("exchange permissions could not be confirmed")
        if any("withdraw" in grant.lower() for grant in grants):
            raise PermissionCheckError("withdrawal permission is not allowed")
        # Wallet transfer privileges can move assets, so they do not qualify as
        # trading-only permissions even when the exchange labels them transfers.
        if scope.lower() not in trading_scopes and grants:
            raise PermissionCheckError("non-trading wallet permission is not allowed")
        active = active or bool(grants)
    if not active:
        raise PermissionCheckError("trading permission could not be confirmed")
    spot_trading = "SpotTrade" in permissions.get("Spot", [])
    if not spot_trading:
        raise PermissionCheckError("spot trading permission could not be confirmed")


def reject_withdrawal_permissions(details: object) -> None:
    """Backward-compatible fail-closed check for known withdrawal indicators."""
    if not isinstance(details, dict):
        raise PermissionCheckError("exchange permissions could not be confirmed")
    if _withdrawal_enabled(details):
        raise PermissionCheckError("withdrawal permission is not allowed")
    if "enableWithdrawals" in details:
        verify_binance_permissions(details)
        return
    verify_bybit_permissions(details)

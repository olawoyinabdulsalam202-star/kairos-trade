from bot.engine import Engine, Position


class FakeExchange:
    def __init__(self):
        self.protected = False
        self.placed = []

    def fetch_free(self, currency):
        return 0.5

    def has_protection(self, symbol):
        return self.protected

    def place_protection(self, symbol, qty, stop, take):
        self.placed.append((symbol, qty, stop, take))
        self.protected = True
        return {"orderIds": ["stop", "take"]}


class FakeAlerts:
    def send(self, text):
        pass


class FakeStore:
    def __init__(self):
        self.rows = []

    def upsert_trade(self, row):
        self.rows.append(row)


def test_reconciliation_restores_missing_exchange_stop():
    engine = object.__new__(Engine)
    engine.positions = {"BTC/USDT": Position("trade", "BTC/USDT", 0.6, 100, 98, 104, "now", 80)}
    engine.ex = FakeExchange()
    engine.alerts, engine.store = FakeAlerts(), FakeStore()
    engine.halt_reason = None
    engine.reconcile([{"id": "trade", "symbol": "BTC/USDT", "status": "open", "qty": 0.6,
                       "entry": 100, "stop_loss": 98, "take_profit": 104, "opened_at": "now"}])
    assert engine.positions["BTC/USDT"].qty == 0.5
    assert engine.ex.placed == [("BTC/USDT", 0.5, 98, 104)]
    assert engine.positions["BTC/USDT"].protection["orderIds"] == ["stop", "take"]

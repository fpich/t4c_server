"""Fitting du paquet 45 : échantillonne l'original et le serveur Python,
compare chaque octet aux composantes de l'heure réelle (UTC et local)."""
from __future__ import annotations

import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))

from tools.diff_test import Probe  # noqa: E402
from t4c.protocol import PacketID  # noqa: E402


def sample(probe: Probe, label: str, n: int, interval: float) -> None:
    print(f"--- {label} ---")
    rows = []
    for i in range(n):
        probe.send_request(int(PacketID.GET_TIME))
        replies = probe.collect(time.monotonic() + 2)
        for r in replies:
            if r.packet_id == int(PacketID.GET_TIME):
                rows.append((time.time(), r.body))
        time.sleep(interval)
    for t, body in rows:
        dt_utc = datetime.fromtimestamp(t, tz=timezone.utc)
        dt_local = datetime.fromtimestamp(t)
        print(
            f"epoch={t:.1f} utc={dt_utc.strftime('%H:%M:%S')} loc={dt_local.strftime('%H:%M:%S')} "
            f"body={body.hex(' ')} "
            f"(utc se/min/h={dt_utc.second}/{dt_utc.minute}/{dt_utc.hour} "
            f"loc se/min/h={dt_local.second}/{dt_local.minute}/{dt_local.hour})"
        )


def main() -> int:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 6
    interval = float(sys.argv[2]) if len(sys.argv) > 2 else 7.0
    sample(Probe("127.0.0.1", 11677), "original Wine", n, interval)
    sample(Probe("127.0.0.1", 11678), "python", n, interval)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
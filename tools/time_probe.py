"""Sonde packet 45 : échantillonne le serveur original pour en déduire la logique horaire.

Usage : python3 tools/time_probe.py [host] [port] [intervalle_s] [n_samples]
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))

from tools.diff_test import Probe  # noqa: E402
from t4c.protocol import PacketID  # noqa: E402


def main() -> int:
    host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 11677
    interval = float(sys.argv[3]) if len(sys.argv) > 3 else 10.0
    n = int(sys.argv[4]) if len(sys.argv) > 4 else 3
    p = Probe(host, port)
    print("horodate locale (UTC) -> réponse paquet 45")
    for i in range(n):
        p.send_request(int(PacketID.GET_TIME))
        # Horodatage à l'envoi : collect() attend la fenêtre complète.
        sent_at = time.time()
        replies = p.collect(time.monotonic() + 3)
        for r in replies:
            if r.packet_id == int(PacketID.GET_TIME):
                print(f"{sent_at:.3f}  {r.body.hex(' ')}")
        if i < n - 1:
            time.sleep(interval)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
"""Calibration horaire du serveur original : échantillonne le paquet 45 et
produit les valeurs --game-epoch / --game-rate à passer à run_server.py.

Modèle (cf. t4c/game_time.py) : l'affichage est
``(seed_seconds_of_day + rate * (t - epoch_seed)) mod 86400`` avec le seed
07:00:00 (25200 s dans la journée). On ajuste en moindres carrés centrés
s(t) = a + rate * (t - t0) sur les « secondes dans la journée » observées
(dépliées si un échantillon franchit minuit), puis on remonte :

  t_mid   = t0 - a / rate          (instant du dernier minuit franchis)
  epoch   = t_mid + 25200 / rate   (instant où l'horloge affiche le seed)

Usage : python3 tools/time_calibrate.py [host] [port] [intervalle_s] [n]
"""
from __future__ import annotations

import sys
import time

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))

from tools.diff_test import Probe  # noqa: E402
from t4c.protocol import PacketID  # noqa: E402

SECONDS_PER_DAY = 86400
SEED_SECONDS_OF_DAY = 7 * 3600  # seed 07:00:00


def main() -> int:
    host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 11677
    interval = float(sys.argv[3]) if len(sys.argv) > 3 else 10.0
    n = int(sys.argv[4]) if len(sys.argv) > 4 else 8

    probe = Probe(host, port)
    samples: list[tuple[float, int, int, int, int, int, int]] = []  # (t, s, m, h, w, d, mo), y omis
    for i in range(n):
        probe.send_request(int(PacketID.GET_TIME))
        # Horodatage au plus près de l'envoi : collect() attend la fenêtre
        # complète, horodater après introduirait un biais de ~3 s réelles
        # (~60 s de jeu à rate 20).
        sent_at = time.time()
        replies = probe.collect(time.monotonic() + 3)
        for r in replies:
            if r.packet_id == int(PacketID.GET_TIME) and len(r.body) >= 8:
                b = r.body
                samples.append(
                    (sent_at, b[0], b[1], b[2], b[3], b[4], b[5])
                )
        if i < n - 1:
            time.sleep(interval)

    if len(samples) < 3:
        print(f"trop peu d'échantillons : {len(samples)}")
        return 1

    # Dépliage : si l'échantillon suivant « recule » de plus d'une demi-journée,
    # il a franchi minuit → on ajoute un jour au fil du temps.
    unfolded: list[float] = []
    prev = None
    for t, s, _m, _h, _w, _d, _mo in samples:
        v = float(s + 60 * _m + 3600 * _h)
        if prev is not None and v - prev < -SECONDS_PER_DAY / 2:
            v += SECONDS_PER_DAY
        unfolded.append(v)
        prev = v

    ts = [t for t, *_ in samples]
    t0 = sum(ts) / len(ts)
    # Moindres carrés centrés : rate = cov(t, s) / var(t).
    s0 = sum(unfolded) / len(unfolded)  # s(t0) : régression centrée
    var_t = sum((t - t0) ** 2 for t in ts)
    cov_ts = sum((t - t0) * (s - s0) for t, s in zip(ts, unfolded))
    rate = cov_ts / var_t
    # s(t) = s0 + rate*(t - t0) ; minuit franchis en t_mid où s = 0.
    residuals = [abs(s0 + rate * (t - t0) - s) for t, s in zip(ts, unfolded)]
    t_mid = t0 - s0 / rate
    epoch_seed = t_mid + SEED_SECONDS_OF_DAY / rate

    # Vérification à priori : état prédit au dernier échantillon.
    last_t, last_s, last_m, last_h, last_w, last_d, last_mo = samples[-1]
    total = SEED_SECONDS_OF_DAY + int((last_t - epoch_seed) * rate)
    pred = (total % 60, (total // 60) % 60, (total // 3600) % 24)
    obs = (last_s, last_m, last_h)

    print(f"échantillons : {len(samples)} sur {ts[-1] - ts[0]:.1f} s")
    print(f"rate    = {rate:.6f}")
    print(f"epoch   = {epoch_seed:.3f}  (instant du seed 07:00:00 day 2)")
    print(f"résidus max = {max(residuals):.3f} s")
    print(f"vérif dernier échantillon : prédit {pred[0]:02d}:{pred[1]:02d}:{pred[2]:02d} "
          f"observé {obs[0]:02d}:{obs[1]:02d}:{obs[2]:02d}")
    print()
    print("python3 run_server.py ... --game-epoch "
          f"{epoch_seed:.3f} --game-rate {rate:.6f} ...")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
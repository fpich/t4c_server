"""Tests de l'horloge de jeu (paquet 45) — RE binaire original 1.25 FR.

Références : IncTime @ 0x488AF0 (chaîne de portage, bornes [60,60,24,7,4,12]),
Create @ 0x472E46 (seed [0,0,7,2,0,6,1997]), boucle 0x472200 (~20 Hz).
Échantillon du fil capturé sur le serveur Wine : ``0c 32 0e 00 02 06 07 cd``
= sec 12, min 50, hour 14, week 0, day 2, month 6, year 1997.
"""

from __future__ import annotations

import time

import pytest

from t4c.game_time import DEFAULT_SEED, GameClock, GameTime


def test_epoch_zero_reproduces_the_seed():
    clock = GameClock(epoch=1000.0, rate=20.0)
    assert clock.now(at=1000.0) == GameTime(
        second=0, minute=0, hour=7, day=2, week=0, month=6, year=1997
    )


def test_second_tick_advances_one_second():
    clock = GameClock(epoch=0.0, rate=20.0)
    gt = clock.now(at=0.05)  # 1 tick = 1 seconde de jeu
    assert gt.second == 1
    assert (gt.minute, gt.hour, gt.day, gt.week, gt.month, gt.year) == (0, 7, 2, 0, 6, 1997)


def test_no_negative_time_walking():
    clock = GameClock(epoch=100.0, rate=20.0)
    # avant l'epoch : clamp à 0 tick, état = seed (pas de temps négatif).
    assert clock.now(at=50.0) == GameTime(
        second=0, minute=0, hour=7, day=2, week=0, month=6, year=1997
    )


def test_carry_chain_matches_binary_bounds():
    # rate=1.0 : 1 seconde réelle = 1 seconde de jeu, `at` = secondes de jeu.
    clock = GameClock(epoch=0.0, rate=1.0)
    # 60 secondes -> minute porte, second se remet à 0.
    gt = clock.now(at=60.0)
    assert (gt.second, gt.minute, gt.hour) == (0, 1, 7)
    # 3600 secondes -> hour 7->8.
    gt = clock.now(at=3600.0)
    assert (gt.hour, gt.minute, gt.second) == (8, 0, 0)
    # 17h après le seed (07:00) = minuit franchi, puis un jour complet :
    # deux minuits franchis → day 2→4, hour 0 (Hour==24→0/Day++).
    gt = clock.now(at=(24 - 7) * 3600 + 86400)
    assert (gt.hour, gt.day) == (0, 4)


def test_day_boundary_carries_hour_wrap():
    # Régression portage jour/nuit : le seed 07:00:00 day 2 + 17h (61200 s
    # de jeu) franchit le premier minuit → Hour==24→0/Day++ : day 3, 00:00:00.
    clock = GameClock(epoch=0.0, rate=1.0)
    gt = clock.now(at=61200.0)
    assert (gt.hour, gt.minute, gt.second, gt.day) == (0, 0, 0, 3)
    # Un tick de moins : 23:59:59, encore day 2.
    gt2 = clock.now(at=61199.0)
    assert (gt2.hour, gt2.minute, gt2.second, gt2.day) == (23, 59, 59, 2)


def test_week_and_month_rollovers():
    clock = GameClock(epoch=0.0, rate=1.0)
    # 7 jours -> day wrap à la valeur du seed (2) et week 0->1 (Day==7→0/Week++).
    gt = clock.now(at=7 * 86400)
    assert (gt.day, gt.week) == (2, 1)
    # 28 jours -> month 6->7, day revient au seed (28 % 7 = 0 jour de décalage).
    gt = clock.now(at=28 * 86400)
    assert (gt.month, gt.day) == (7, 2)
    # 336 jours (12 mois de 28 j) -> month 12=>0 puis 6 mois encore : 6+12=18
    # → wrap deux fois → month 6 ; year 1997->1998.
    gt = clock.now(at=336 * 86400)
    assert (gt.month, gt.year) == (6, 1998)


def test_wire_fields_order_matches_capture():
    # Échantillon original : sec=12 min=50 hour=14 week=0 day=2 month=6 year=1997.
    # Le seed est 07:00:00 day 2 : il faut 7h + 50m + 12s pour y arriver.
    clock = GameClock(epoch=0.0, rate=1.0)
    at = 7 * 3600 + (50 * 60) + 12
    assert clock.wire_fields(at=at) == (12, 50, 14, 0, 2, 6, 1997)
    # À rate réel 20 Hz, le même état demande at = secondes_jeu / 20.
    clock20 = GameClock(epoch=0.0, rate=20.0)
    assert clock20.wire_fields(at=at / 20) == (12, 50, 14, 0, 2, 6, 1997)


def test_default_epoch_is_now():
    clock = GameClock(rate=20.0)
    # Sans epoch explicite, l'horloge démarre à l'instant courant : état = seed.
    assert clock.now(at=clock._epoch) == GameTime(
        second=0, minute=0, hour=7, day=2, week=0, month=6, year=1997
    )
    assert isinstance(clock.now(), GameTime)


def test_seed_validation():
    with pytest.raises(ValueError):
        GameClock(seed=(1, 2, 3))


def test_seed_is_the_documented_one():
    assert DEFAULT_SEED == (0, 0, 7, 2, 0, 6, 1997)


def test_server_exposes_game_clock():
    from t4c.config import ServerConfig
    from t4c.server import T4CServerProtocol

    cfg = ServerConfig(game_epoch=0.0, game_rate=1.0)
    server = T4CServerProtocol(config=cfg)
    assert server.game_clock.wire_fields(at=7 * 3600 + 50 * 60 + 12) == (12, 50, 14, 0, 2, 6, 1997)


def test_wall_time_never_goes_backwards():
    clock = GameClock(epoch=None, rate=20.0)
    t0 = time.time()
    gt1 = clock.now()
    gt2 = clock.now(at=t0 + 10)
    # le champ (year, month, day, hour, minute, second) est monotone en pratique
    assert (gt2.year, gt2.month, gt2.day, gt2.hour, gt2.minute, gt2.second) >= (
        gt1.year, gt1.month, gt1.day, gt1.hour, gt1.minute, gt1.second
    )
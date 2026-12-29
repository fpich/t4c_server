"""Horloge de jeu du serveur T4C (reverse engineering binaire original).

Décodage dans ``T4C Server.exe`` (1.25 FR) :

- ``Create`` @ 0x472E46 : initialise la structure temporelle à partir de deux
  tables de 7 dwords. La table courante est semée avec
  ``[0, 0, 7, 2, 0, 6, 1997]`` (Second=0, Minute=0, Hour=7, Day=2, Week=0,
  Month=6, Year=1997 — date figée observée dans les captures) et la table
  des bornes avec ``[60, 60, 24, 7, 4, 12, <garbage>]``.
- ``IncTime`` @ 0x488AF0 : un « tick » incrémente ``Second`` puis propage les
  retours à la chaîne de portage contre les bornes :
  Second==60→0/Minute++, Minute==60→0/Hour++, Hour==24→0/Day++,
  Day==7→0/Week++, Week==4→0/Month++, Month==12→0/Year++ (Year ne wrappe pas).
- Boucle de jeu @ 0x472200 : ``Sleep(50)`` puis ``IncTime`` à chaque itération
  → environ 20 ticks par seconde réelle (20× accéléré).

Le fil (paquet 45) transmet les champs courants dans cet ordre :
``u8 Second, u8 Minute, u8 Hour, u8 Week, u8 Day, u8 Month, u16 Year BE``
(échantillon capturé : ``0c 32 0e 00 02 06 07 cd`` = 12s 50m 14h,
week 0, day 2, month 6, year 1997).

On calcule l'état **à la demande** depuis un epoch et un rate : pas de tâche
de tick, donc pas de dérive accumulée entre deux interrogations du client.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

# Seed observé sur le fil : 2 juillet 1997, 07:00:00 (champs dans l'ordre
# mémoire [Second, Minute, Hour, Day, Week, Month, Year]).
DEFAULT_SEED = (0, 0, 7, 2, 0, 6, 1997)
# Borne de portage (tMaxTime @ 0x516330) : Year ne wrappe pas.
CARRY_CAPS = (60, 60, 24, 7, 4, 12)

SECONDS_PER_DAY = 24 * 60 * 60
DAYS_PER_WEEK = 7
DAYS_PER_MONTH = 4 * DAYS_PER_WEEK  # 28
DAYS_PER_YEAR = 12 * DAYS_PER_MONTH  # 336


@dataclass(frozen=True)
class GameTime:
    """Les 7 champs de l'horloge de jeu, dans l'ordre mémoire du binaire."""

    second: int
    minute: int
    hour: int
    day: int
    week: int
    month: int
    year: int


class GameClock:
    """Horloge de jeu déterministe : état dérivé de ``(now - epoch) * rate``.

    ``epoch`` est l'instant (time.time()) où le compteur de jeu était au seed ;
    ``rate`` est le nombre de ticks de jeu par seconde réelle (défaut 20, cf.
    boucle 0x472200 avec Sleep(50)). Pour aligner sur un serveur original en
    marche, on peut recaler ``epoch``/``rate`` au démarrage (--game-epoch /
    --game-rate) à partir d'échantillons du paquet 45.
    """

    def __init__(
        self,
        epoch: float | None = None,
        rate: float = 20.0,
        seed: tuple[int, ...] = DEFAULT_SEED,
    ) -> None:
        if len(seed) != 7:
            raise ValueError("seed doit contenir 7 champs (sec, min, hour, day, week, month, year)")
        self._epoch = epoch if epoch is not None else time.time()
        self._rate = float(rate)
        self._seed = tuple(seed)  # (second, minute, hour, day, week, month, year)

    def now(self, at: float | None = None) -> GameTime:
        """État courant de l'horloge de jeu (calcul à la demande, sans drift)."""
        now = at if at is not None else time.time()
        ticks = int((now - self._epoch) * self._rate)
        if ticks < 0:
            ticks = 0
        seed_second, seed_minute, seed_hour, seed_day, seed_week, seed_month, seed_year = self._seed
        # La chaîne de portage est linéaire : le temps du seed (hour/minute/
        # second) est ajouté aux ticks, puis Hour==24→0/Day++ signifie que le
        # day compte les minuits franchis depuis le seed — sans quoi le jour
        # ne s'incrémenterait pas quand l'heure wrappe après le seed du matin.
        seed_seconds_of_day = seed_hour * 3600 + seed_minute * 60 + seed_second
        total_seconds = seed_seconds_of_day + ticks
        days_offset = total_seconds // SECONDS_PER_DAY
        seconds_in_day = total_seconds % SECONDS_PER_DAY
        return GameTime(
            second=seconds_in_day % 60,
            minute=(seconds_in_day // 60) % 60,
            hour=seconds_in_day // 3600,
            day=(seed_day + days_offset) % DAYS_PER_WEEK,
            week=(seed_week + days_offset // DAYS_PER_WEEK) % 4,
            month=(seed_month + days_offset // DAYS_PER_MONTH) % 12,
            year=seed_year + days_offset // DAYS_PER_YEAR,
        )

    def wire_fields(self, at: float | None = None) -> tuple[int, int, int, int, int, int, int]:
        """Champs dans l'ordre du fil du paquet 45 : sec, min, hour, week, day, month, year."""
        gt = self.now(at)
        return gt.second, gt.minute, gt.hour, gt.week, gt.day, gt.month, gt.year
"""Diff-test byte-level : serveur Python vs serveur original 1.25 sous Wine.

Procédure (voir docs/SERVEUR_ORIGINAL_WINE_LOCAL.md) :
  1. Serveur original : prefix ~/.wine-t4c-orig, port UDP 11677 (127.0.0.1).
  2. Serveur Python   : lancé sur un autre port, ex. 11678 :
       python3 run_server.py --host 127.0.0.1 --port 11678 \
           --server-version 125 --motd "" --database ""

Usage :
    python3 tools/diff_test.py                     # tous les scénarios
    python3 tools/diff_test.py --only motd,patch   # sous-ensemble
    python3 tools/diff_test.py --json rapport.json

Chaque scénario envoie les mêmes requêtes C2S aux deux serveurs et compare
les réponses S2C au niveau octet. Les champs inherently variables (heure du
paquet 45, stats aléatoires du 25, messages d'erreur localisés) sont
comparés structurellement et le reste au bit près.

Code de sortie : 0 si tous les scénarios passent, 1 sinon.
"""

from __future__ import annotations

import argparse
import json
import socket
import struct
import sys
import time
from dataclasses import dataclass, field

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))

from t4c.codec import PacketReader, PacketWriter, decode_datagram  # noqa: E402
from t4c.protocol import PacketID  # noqa: E402
from t4c.transport import (  # noqa: E402
    decode_transport,
    encode_ack,
    encode_transport,
)


@dataclass
class Reply:
    packet_id: int
    body: bytes
    raw: bytes


@dataclass
class ScenarioResult:
    name: str
    ok: bool = False
    py: list[Reply] = field(default_factory=list)
    orig: list[Reply] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


class Probe:
    """Client UDP minimal : envoie des requêtes T4C et ACK les données reçues."""

    def __init__(self, host: str, port: int, timeout: float = 4.0):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.settimeout(timeout)
        self.host = host
        self.port = port
        self._seq = 0x1000

    def send_request(self, packet_id: int, body: bytes = b"") -> None:
        writer = PacketWriter(packet_id)
        if body:
            writer.write_bytes(body)
        app = writer.to_datagram()
        wire = encode_transport(app, sequence=self._seq & 0xFFFFFFFF)
        self._seq += 1
        self.sock.sendto(wire, (self.host, self.port))

    def collect(self, deadline: float) -> list[Reply]:
        """Lit toutes les données recevables jusqu'à la deadline, en ACKant."""
        replies: list[Reply] = []
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self.sock.settimeout(remaining)
            try:
                raw = self.sock.recvfrom(4096)[0]
            except socket.timeout:
                break
            try:
                tp = decode_transport(raw)
            except Exception as exc:
                print(f"  ! transport illisible : {exc}")
                continue
            if tp.is_ack:
                continue  # le pair ACK nos requêtes ; rien à faire
            # ACK le datagramme du serveur pour stopper sa retransmission SAFE.
            self.sock.sendto(encode_ack(tp.sequence), (self.host, self.port))
            try:
                pkt = decode_datagram(tp.payload)
            except Exception as exc:
                print(f"  ! payload illisible (id transport {tp.flags:#06x}) : {exc}")
                continue
            replies.append(Reply(pkt.packet_id, pkt.body, raw))
        return replies


def hexdump(data: bytes, limit: int = 64) -> str:
    head = data[:limit].hex(" ")
    if len(data) > limit:
        head += f" … ({len(data)} o au total)"
    return head


def cstring(data: bytes, off: int) -> tuple[str, int]:
    """Lit une CString préfixée u16 BE ; retourne (texte, nouveau_offset)."""
    if off + 2 > len(data):
        return "", off
    (n,) = struct.unpack_from(">H", data, off)
    off += 2
    return data[off : off + n].decode("cp1252", "replace"), off + n


def pascal(data: bytes, off: int) -> tuple[str, int]:
    """Lit une chaîne préfixée u8 (format des requêtes 14/25/13)."""
    if off + 1 > len(data):
        return "", off
    n = data[off]
    off += 1
    return data[off : off + n].decode("cp1252", "replace"), off + n


# ---------------------------------------------------------------------------
# Comparateurs
# ---------------------------------------------------------------------------

def compare_exact(name: str, a: bytes, b: bytes) -> tuple[bool, list[str]]:
    notes = []
    if a == b:
        return True, notes
    notes.append(f"{name} : Python={hexdump(a)} | original={hexdump(b)}")
    return False, notes


def compare_time(name: str, a: bytes, b: bytes) -> tuple[bool, list[str]]:
    """Paquet 45 : 6×u8 (se, min, h, week, day, mois) + u16 BE année.

    Les deux requêtes partent à quelques ms d'intervalle : on compare les
    secondes dans la journée (tolérance ±2 s de jeu, différence wrapped à
    minuit) et l'égalité exacte des champs calendaires. Une comparaison
    champ à champ à ±1 masquerait un retard d'exactement une minute.
    """
    notes = []
    if len(a) != len(b):
        notes.append(f"time : longueurs {len(a)} vs {len(b)}")
        return False, notes
    if len(a) < 8:
        notes.append(f"time : trop court ({len(a)} o)")
        return False, notes
    ya, yb = struct.unpack_from(">H", a, 6), struct.unpack_from(">H", b, 6)
    if ya != yb:
        notes.append(f"time : années {ya} vs {yb}")
        return False, notes
    if a[3:6] != b[3:6]:
        notes.append(f"time : semaine/jour/mois {a[3:6].hex(' ')} vs {b[3:6].hex(' ')}")
        return False, notes
    sod_a = a[0] + 60 * a[1] + 3600 * a[2]
    sod_b = b[0] + 60 * b[1] + 3600 * b[2]
    diff = (sod_a - sod_b) % 86400
    if diff > 43200:
        diff -= 86400
    if abs(diff) > 2:
        notes.append(f"time : secondes dans la journée {sod_a} vs {sod_b} (écart {diff:+d} s)")
        return False, notes
    return True, notes


def compare_prefix_result(name: str, a: bytes, b: bytes, note_tail: str = "") -> tuple[bool, list[str]]:
    """Compare le premier octet (résultat) et signale les suites divergentes."""
    notes = []
    ok = True
    if len(a) != len(b):
        notes.append(f"{name} : longueurs {len(a)} vs {len(b)}")
        ok = False
    n = min(len(a), len(b))
    if n >= 1 and a[0] != b[0]:
        notes.append(f"{name} : résultat {a[0]} vs {b[0]}")
        ok = False
    if a[1:] != b[1:]:
        notes.append(f"{name} : queue divergente Python={hexdump(a[1:])} | original={hexdump(b[1:])} ({note_tail})")
        ok = False
    return ok, notes


# ---------------------------------------------------------------------------
# Scénarios
# ---------------------------------------------------------------------------

def scenario_pre_session(probe_py: Probe, probe_orig: Probe, tag: str) -> list[ScenarioResult]:
    """Phases indépendantes : 66 MOTD, 91 patch, 65 version, 45 time."""
    results = []

    # 66 MOTD — CString vide sur l'original (trace validée 2026-10-13).
    r = ScenarioResult("66_motd")
    for p in (probe_py, probe_orig):
        p.send_request(int(PacketID.MESSAGE_OF_THE_DAY))
    replies = {p: p.collect(time.monotonic() + 4.0) for p in (probe_py, probe_orig)}
    _match_single(r, replies[probe_py], replies[probe_orig], PacketID.MESSAGE_OF_THE_DAY, compare_exact)
    results.append(r)

    # 91 patch : u32 version + 4 CString + u16 langue.
    r = ScenarioResult("91_patch")
    for p in (probe_py, probe_orig):
        p.send_request(int(PacketID.QUERY_PATCH_SERVER_INFO))
    replies = {p: p.collect(time.monotonic() + 4.0) for p in (probe_py, probe_orig)}
    _match_single(r, replies[probe_py], replies[probe_orig], PacketID.QUERY_PATCH_SERVER_INFO, compare_exact)
    results.append(r)

    # 65 version : u32 version + u16 nb endpoints + {u16 port, CString host}*.
    r = ScenarioResult("65_version")
    for p in (probe_py, probe_orig):
        p.send_request(int(PacketID.QUERY_SERVER_VERSION))
    replies = {p: p.collect(time.monotonic() + 4.0) for p in (probe_py, probe_orig)}
    _match_single(r, replies[probe_py], replies[probe_orig], PacketID.QUERY_SERVER_VERSION, compare_exact)
    results.append(r)

    # 45 time : structurelle (heure vivante).
    r = ScenarioResult("45_time")
    for p in (probe_py, probe_orig):
        p.send_request(int(PacketID.GET_TIME))
    replies = {p: p.collect(time.monotonic() + 4.0) for p in (probe_py, probe_orig)}
    _match_single(r, replies[probe_py], replies[probe_orig], PacketID.GET_TIME, compare_time)
    results.append(r)
    return results


def _match_single(result: ScenarioResult, py: list[Reply], orig: list[Reply], pid: int, cmp) -> None:
    py_r = [x for x in py if x.packet_id == pid]
    orig_r = [x for x in orig if x.packet_id == pid]
    if not py_r:
        result.notes.append("Python : aucune réponse au paquet attendu")
        result.ok = False
        return
    if not orig_r:
        result.notes.append("Original : aucune réponse (serveur Wine arrêté ou flux inconnu)")
        result.ok = False
        return
    if len(py_r) > 1:
        result.notes.append(f"Python : {len(py_r)} réponses pour id {pid} (doublon ?)")
    if len(orig_r) > 1:
        result.notes.append(f"Original : {len(orig_r)} réponses pour id {pid}")
    extra_py = [x.packet_id for x in py if x.packet_id != pid]
    extra_orig = [x.packet_id for x in orig if x.packet_id != pid]
    if extra_py:
        result.notes.append(f"Python : paquets extra {extra_py}")
    if extra_orig:
        result.notes.append(f"Original : paquets extra {extra_orig}")
    ok, notes = cmp(result.name, py_r[0].body, orig_r[0].body)
    result.ok = ok
    result.notes.extend(notes)
    result.py = py_r
    result.orig = orig_r


def scenario_login(probe_py: Probe, probe_orig: Probe, account: str, password: str, char_name: str = "") -> list[ScenarioResult]:
    """14 REGISTER_ACCOUNT : les 3 cas capturés sur l'original 1.25
    (succès, mot de passe faux, compte inconnu), comparés au byte près.
    Une sonde neuve par cas (port source différent) pour éviter tout
    état de session d'un cas à l'autre."""
    results = []
    cases = [
        ("14_login_ok", account, password),
        ("14_login_bad_password", account, password + "_faux"),
        ("14_login_unknown_account", account + "_inconnu", password),
    ]
    for name, acc, pw in cases:
        r = ScenarioResult(name)
        body = bytes([len(acc)]) + acc.encode() + bytes([len(pw)]) + pw.encode() + struct.pack(">hh", 0, 0)
        py = Probe(probe_py.host, probe_py.port)
        orig = Probe(probe_orig.host, probe_orig.port)
        for p in (py, orig):
            p.send_request(int(PacketID.REGISTER_ACCOUNT), body)
        replies = {p: p.collect(time.monotonic() + 5.0) for p in (py, orig)}
        _match_single(r, replies[py], replies[orig], int(PacketID.REGISTER_ACCOUNT), compare_exact)
        results.append(r)
    return results


def scenario_create(probe_py: Probe, probe_orig: Probe, account: str, password: str, char_name: str) -> ScenarioResult:
    """14 puis 25 CREATE_PLAYER : 6×u8 questionnaire + u8 len+name.

    Réponse : u8 résultat puis stats aléatoires -> comparaison sur le résultat,
    les stats divergent par conception (rng).
    """
    r = ScenarioResult("25_create")
    login = bytes([len(account)]) + account.encode() + bytes([len(password)]) + password.encode() + struct.pack(">hh", 0, 0)
    create = bytes(6) + bytes([len(char_name)]) + char_name.encode("cp1252")
    for p in (probe_py, probe_orig):
        p.send_request(int(PacketID.REGISTER_ACCOUNT), login)
        p.collect(time.monotonic() + 2.0)
        p.send_request(int(PacketID.CREATE_PLAYER), create)
    replies = {p: p.collect(time.monotonic() + 5.0) for p in (probe_py, probe_orig)}
    _match_single(r, replies[probe_py], replies[probe_orig], int(PacketID.CREATE_PLAYER),
                  lambda name, a, b: compare_prefix_result(name, a, b, "stats aléatoires"))
    return r


def scenario_enter(probe_py: Probe, probe_orig: Probe, account: str, password: str, char_name: str) -> ScenarioResult:
    """14 puis 13 PUT_PLAYER_IN_GAME : u8 len+name ; réponse u8 résultat + stats."""
    r = ScenarioResult("13_enter")
    login = bytes([len(account)]) + account.encode() + bytes([len(password)]) + password.encode() + struct.pack(">hh", 0, 0)
    enter = bytes([len(char_name)]) + char_name.encode("cp1252")
    for p in (probe_py, probe_orig):
        p.send_request(int(PacketID.REGISTER_ACCOUNT), login)
        p.collect(time.monotonic() + 2.0)
        p.send_request(int(PacketID.PUT_PLAYER_IN_GAME), enter)
    replies = {p: p.collect(time.monotonic() + 6.0) for p in (probe_py, probe_orig)}
    _match_single(r, replies[probe_py], replies[probe_orig], int(PacketID.PUT_PLAYER_IN_GAME),
                  lambda name, a, b: compare_prefix_result(name, a, b, "stats/monde"))
    return r


def scenario_chat(probe_py: Probe, probe_orig: Probe, account: str, password: str, char_name: str) -> ScenarioResult:
    """Entrée en monde puis 46 FROM_PREINGAME_TO_INGAME + 52 liste des canaux.

    Réponses attendues : 46 = u8 résultat (+ unités en vue), 52 -> S2C 75
    = u16 nb canaux {u16 len, nom, u8 écoute}*. Les canaux configurés
    divergent légitimement entre les deux mondes de dev.
    """
    r = ScenarioResult("46_chat")
    login = bytes([len(account)]) + account.encode() + bytes([len(password)]) + password.encode() + struct.pack(">hh", 0, 0)
    enter = bytes([len(char_name)]) + char_name.encode("cp1252")
    for p in (probe_py, probe_orig):
        p.send_request(int(PacketID.REGISTER_ACCOUNT), login)
        p.collect(time.monotonic() + 2.0)
        p.send_request(int(PacketID.PUT_PLAYER_IN_GAME), enter)
        p.collect(time.monotonic() + 4.0)
        p.send_request(int(PacketID.FROM_PREINGAME_TO_INGAME))
        p.collect(time.monotonic() + 4.0)
        p.send_request(int(PacketID.GET_PUBLIC_CHATTER_CHANNEL_LIST))
    replies = {p: p.collect(time.monotonic() + 5.0) for p in (probe_py, probe_orig)}

    # 46 : résultat byte-exact, suite signalée.
    py46 = [x for x in replies[probe_py] if x.packet_id == int(PacketID.FROM_PREINGAME_TO_INGAME)]
    orig46 = [x for x in replies[probe_orig] if x.packet_id == int(PacketID.FROM_PREINGAME_TO_INGAME)]
    if py46 and orig46:
        ok, notes = compare_prefix_result("46_enter", py46[0].body, orig46[0].body, "unités en vue")
        r.ok = ok
        r.notes.extend(notes)
    else:
        r.ok = False
        r.notes.append("46 : réponse manquante d'un côté")

    # 52 -> S2C 75 : liste des canaux, comparée structurellement.
    py75 = [x for x in replies[probe_py] if x.packet_id == int(PacketID.GET_CHATTER_CHANNEL_LIST)]
    orig75 = [x for x in replies[probe_orig] if x.packet_id == int(PacketID.GET_CHATTER_CHANNEL_LIST)]
    if py75 and orig75:
        r.notes.append(f"52/75 canaux : Python={hexdump(py75[0].body)} | original={hexdump(orig75[0].body)}")
    else:
        r.notes.append("52/75 : liste des canaux manquante d'un côté")
    r.py = replies[probe_py]
    r.orig = replies[probe_orig]
    return r


SCENARIOS = {
    "motd": lambda a, b, t: scenario_pre_session(a, b, t)[0],
    "patch": lambda a, b, t: scenario_pre_session(a, b, t)[1],
    "version": lambda a, b, t: scenario_pre_session(a, b, t)[2],
    "time": lambda a, b, t: scenario_pre_session(a, b, t)[3],
    "login": scenario_login,
    "create": scenario_create,
    "enter": scenario_enter,
    "chat": scenario_chat,
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Diff-test byte-level Python vs original Wine")
    parser.add_argument("--python-host", default="127.0.0.1")
    parser.add_argument("--python-port", type=int, default=11678)
    parser.add_argument("--orig-host", default="127.0.0.1")
    parser.add_argument("--orig-port", type=int, default=11677)
    parser.add_argument("--account", default="diffprobe")
    parser.add_argument("--password", default="diffprobe")
    parser.add_argument("--char-name", default=None, help="nom de perso unique par défaut (DiffProbe<NN>)")
    parser.add_argument("--only", default="motd,patch,version,time",
                        help="scénarios séparés par des virgules (motd,patch,version,time,login,create,enter,chat)")
    parser.add_argument("--json", default=None, help="chemin du rapport JSON")
    args = parser.parse_args()

    # Nom de personnage unique par run pour éviter les collisions de persistance.
    char_name = args.char_name or f"DiffProbe{int(time.time()) % 100000:05d}"

    selected = [s.strip() for s in args.only.split(",") if s.strip()]
    unknown = [s for s in selected if s not in SCENARIOS]
    if unknown:
        print(f"Scénarios inconnus : {unknown}. Dispo : {', '.join(SCENARIOS)}")
        return 2

    results: list[ScenarioResult] = []
    for name in selected:
        print(f"\n=== scénario {name} ===")
        if name in ("login", "create", "enter", "chat"):
            py = Probe(args.python_host, args.python_port)
            orig = Probe(args.orig_host, args.orig_port)
            res = SCENARIOS[name](py, orig, args.account, args.password, char_name)
        else:
            # Les 4 scénarios pré-session sont indépendants : un probe par serveur.
            py = Probe(args.python_host, args.python_port)
            orig = Probe(args.orig_host, args.orig_port)
            res = SCENARIOS[name](py, orig, char_name)
        if isinstance(res, list):
            results.extend(res)
        else:
            results.append(res)

    print("\n=== bilan ===")
    failed = 0
    for res in results:
        verdict = "OK " if res.ok else "DIFF"
        print(f"[{verdict}] {res.name}")
        for note in res.notes:
            print(f"       {note}")
        if not res.ok:
            failed += 1
    print(f"\n{len(results) - failed}/{len(results)} scénarios identiques au byte près.")

    if args.json:
        report = {
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "python": f"{args.python_host}:{args.python_port}",
            "original": f"{args.orig_host}:{args.orig_port}",
            "char_name": char_name,
            "results": [
                {
                    "name": res.name,
                    "ok": res.ok,
                    "notes": res.notes,
                    "py_replies": [{"id": r.packet_id, "body": r.body.hex(" ")} for r in res.py],
                    "orig_replies": [{"id": r.packet_id, "body": r.body.hex(" ")} for r in res.orig],
                }
                for res in results
            ],
        }
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2, ensure_ascii=False)
        print(f"Rapport JSON : {args.json}")

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
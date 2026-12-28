"""Régression : reprise du compteur TX après reconnexion depuis le même port.

Bug observé avec le client T4C 1.25 réel sous Wine : quand la session expire et
que le client se reconnecte depuis le MÊME port UDP, le serveur reset son
compteur TX à 0 ; les nouveaux paquets SAFE collisionnaient avec des séquences
déjà acquittées, le client dédupliquait par seq et renvoyait l'ACK de l'ancien
paquet -> deadlock après le 91 QUERY_PATCH_SERVER_INFO.

Le serveur conserve donc la dernière séquence TX par adresse (_tx_seq_memory,
TTL 600 s) et la reprend à la création d'une nouvelle session.
"""

from __future__ import annotations

import asyncio
import time
import unittest

from t4c.config import ServerConfig
from t4c.server import T4CServerProtocol
from t4c.transport import decode_transport

# Datagramme SAFE réel capturé du client 1.25 (requête MOTD, seq=0).
CLIENT_MOTD_QUERY = bytes.fromhex(
    "00 02 12 00 00 00 00 00 00 00 00 00 96 00 42 00 f7 aa"
)


class FakeTransport:
    def __init__(self) -> None:
        self.sent: list[bytes] = []

    def sendto(self, data: bytes, addr) -> None:  # noqa: ANN001
        self.sent.append(data)

    def tx_sequences(self) -> list[int]:
        return [decode_transport(d).sequence for d in self.sent if len(d) > 12]


class TxSeqMemoryTests(unittest.TestCase):
    def _protocol(self) -> T4CServerProtocol:
        proto = T4CServerProtocol(config=ServerConfig())
        proto.transport = FakeTransport()
        return proto

    async def _connect_and_flush(self, proto: T4CServerProtocol, addr) -> None:
        proto.datagram_received(CLIENT_MOTD_QUERY, addr)
        # Laisse la tâche de dispatch (créée via asyncio.create_task) répondre.
        await asyncio.sleep(0.05)

    def test_reconnect_same_port_continues_tx_sequence(self):
        async def main():
            proto = self._protocol()
            addr = ("127.0.0.1", 50261)
            await self._connect_and_flush(proto, addr)
            first_seqs = proto.transport.tx_sequences()
            self.assertTrue(first_seqs, "le serveur doit répondre au MOTD")

            # Expire la session comme le ferait _cleanup_sessions.
            proto.sessions[addr].last_seen_at = time.monotonic() - 1000.0
            proto._cleanup_sessions(time.monotonic())
            self.assertNotIn(addr, proto.sessions)

            # Reconnexion du MÊME port : le client repart avec seq=0 côté RX.
            await self._connect_and_flush(proto, addr)
            second_seqs = proto.transport.tx_sequences()[len(first_seqs):]
            self.assertTrue(second_seqs)
            # Aucune collision : le premier TX de la nouvelle session ne doit
            # pas réutiliser une séquence déjà employée pour cette adresse.
            self.assertNotIn(second_seqs[0], first_seqs)
            self.assertGreater(second_seqs[0], max(first_seqs))

        asyncio.run(main())

    def test_tx_seq_memory_expired_resets_sequence(self):
        async def main():
            proto = self._protocol()
            addr = ("127.0.0.1", 35254)
            await self._connect_and_flush(proto, addr)

            # Mémoire de séquence périmée (> TTL 600 s) : reset légitime.
            proto._tx_seq_memory[addr] = (9, time.monotonic() - 700.0)
            proto.sessions[addr].last_seen_at = time.monotonic() - 1000.0
            proto._cleanup_sessions(time.monotonic())

            first_count = len(proto.transport.tx_sequences())
            await self._connect_and_flush(proto, addr)
            new_seqs = proto.transport.tx_sequences()[first_count:]
            # La première TX de la nouvelle session repart bien à 0.
            self.assertTrue(new_seqs)
            self.assertEqual(new_seqs[0], 0)

        asyncio.run(main())


if __name__ == "__main__":
    unittest.main()
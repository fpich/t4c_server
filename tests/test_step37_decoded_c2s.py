"""Tests des handlers C2S décodés à l'étape 37 (désassemblage RE).

Couvre les 10 opcodes dont le format filaire est confirmé :
28, 36, 54, 58, 71, 72, 74, 85, 86, 93.

Chaque handler décode strictement le corps et loggue les champs (sémantique
serveur non confirmée : aucun envoi S2C attendu). Les tests vérifient :
- un paquet bien formé est accepté sans crash et sans envoi ;
- un paquet tronqué/malformé est rejeté proprement (aucun crash) ;
- les opcodes sont bien routés vers leur handler dédié (plus vers le stub).
"""

import unittest

from t4c.codec import PacketWriter
from t4c.characters import Character, CharacterStore
from t4c.session import ClientSession, SessionState
from t4c.server import T4CServerProtocol
from t4c import handlers as handlers_mod
from t4c.handlers import PacketDispatcher, UNKNOWN_C2S_OPCODES


class FakeServer(T4CServerProtocol):
    """Serveur factice pour les tests."""

    def __init__(self):
        super().__init__()
        self.sent = []
        self.dispatcher = PacketDispatcher()

    def send_packet(self, address, writer, **kwargs):
        self.sent.append((address, bytes(writer._body)))


def make_packet(opcode: int, body: bytes = b"") -> object:
    """Crée un faux paquet décodé pour les tests."""
    return type("Packet", (), {"body": body, "packet_id": opcode})()


DECODED_OPCODES = (28, 36, 54, 58, 71, 72, 74, 85, 86, 93)


class TestStep37Registration(unittest.TestCase):
    """Vérifie le routage des opcodes décodés à l'étape 37."""

    def test_decoded_opcodes_have_dedicated_handlers(self):
        """Chaque opcode décodé est routé vers son handler dédié, pas le stub."""
        dispatcher = PacketDispatcher()
        expected = {
            28: handlers_mod.handle_op28,
            36: handlers_mod.handle_op36,
            54: handlers_mod.handle_op54,
            58: handlers_mod.handle_op58,
            71: handlers_mod.handle_op71,
            72: handlers_mod.handle_op72,
            74: handlers_mod.handle_op74,
            85: handlers_mod.handle_op85,
            86: handlers_mod.handle_op86,
            93: handlers_mod.handle_op93,
        }
        for op, handler in expected.items():
            self.assertIs(dispatcher._handlers[op], handler,
                          f"opcode {op} mal routé")

    def test_remaining_stubs(self):
        """Les 7 opcodes non décodés restent en stub."""
        self.assertEqual(
            UNKNOWN_C2S_OPCODES, (10, 16, 17, 31, 33, 34, 77)
        )
        dispatcher = PacketDispatcher()
        for op in UNKNOWN_C2S_OPCODES:
            self.assertIs(dispatcher._handlers[op],
                          handlers_mod.handle_unknown_packet)


class TestStep37Handlers(unittest.IsolatedAsyncioTestCase):
    """Tests des 10 handlers décodés : bien formé + malformé, sans crash."""

    async def asyncSetUp(self):
        self.server = FakeServer()
        self.server.characters = CharacterStore()
        char = Character(name="Alice", level=5)
        self.server.characters.create("alice", char)

        self.session = ClientSession(address=("127.0.0.1", 11677))
        self.session.state = SessionState.IN_WORLD
        self.session.unit_id = 1
        self.session.active_character = "Alice"
        self.server.sessions["alice"] = self.session

    def _dispatch(self, opcode: int, body: bytes):
        return self.server.dispatcher.dispatch(
            self.server, self.session, make_packet(opcode, body)
        )

    async def test_op28_well_formed(self):
        """28 : string1 + u32 réservé + string2, bien formé."""
        w = PacketWriter(28)
        w.write_u16(5).write_bytes(b"Hello").write_u32(0).write_u16(4).write_bytes(b"World")
        await self._dispatch(28, bytes(w._body))
        self.assertEqual(self.server.sent, [])  # décodage + log uniquement

    async def test_op28_empty_strings(self):
        """28 : deux chaînes vides acceptées."""
        w = PacketWriter(28)
        w.write_u16(0).write_u32(0).write_u16(0)
        await self._dispatch(28, bytes(w._body))
        self.assertEqual(self.server.sent, [])

    async def test_op28_truncated(self):
        """28 : longueur annoncée > corps disponible → rejet propre."""
        w = PacketWriter(28)
        w.write_u16(10).write_bytes(b"abc")  # tronqué
        await self._dispatch(28, bytes(w._body))
        self.assertEqual(self.server.sent, [])

    async def test_op36_well_formed(self):
        """36 : u32 + u16 + u16 (8 octets fixes)."""
        w = PacketWriter(36)
        w.write_u32(0xDEADBEEF).write_u16(1).write_u16(2)
        await self._dispatch(36, bytes(w._body))
        self.assertEqual(self.server.sent, [])

    async def test_op36_truncated(self):
        """36 : moins de 8 octets → rejet propre."""
        await self._dispatch(36, b"\x00\x01\x02")
        self.assertEqual(self.server.sent, [])

    async def test_op54_count_zero(self):
        """54 : count = 0 → pas de tableau ni sentinelle."""
        w = PacketWriter(54)
        w.write_u16(1).write_u16(2).write_u32(3).write_u16(0)
        await self._dispatch(54, bytes(w._body))
        self.assertEqual(self.server.sent, [])

    async def test_op54_with_list(self):
        """54 : count = 2 → deux u32 puis sentinelle u32."""
        w = PacketWriter(54)
        w.write_u16(7).write_u16(8).write_u32(9).write_u16(2)
        w.write_u32(100).write_u32(200).write_u32(0)
        await self._dispatch(54, bytes(w._body))
        self.assertEqual(self.server.sent, [])

    async def test_op54_missing_sentinel(self):
        """54 : sentinelle absente (count annoncée) → rejet propre."""
        w = PacketWriter(54)
        w.write_u16(1).write_u16(2).write_u32(3).write_u16(2)
        w.write_u32(100)  # sentinelle manquante
        await self._dispatch(54, bytes(w._body))
        self.assertEqual(self.server.sent, [])

    async def test_op58_well_formed(self):
        """58 : 6× u8."""
        await self._dispatch(58, bytes([1, 2, 3, 4, 5, 6]))
        self.assertEqual(self.server.sent, [])

    async def test_op58_truncated(self):
        """58 : 5 octets → rejet propre."""
        await self._dispatch(58, bytes([1, 2, 3, 4, 5]))
        self.assertEqual(self.server.sent, [])

    async def test_op71_well_formed(self):
        """71 : u32 + u16 + u16."""
        w = PacketWriter(71)
        w.write_u32(42).write_u16(1).write_u16(2)
        await self._dispatch(71, bytes(w._body))
        self.assertEqual(self.server.sent, [])

    async def test_op71_truncated(self):
        """71 : 5 octets → rejet propre."""
        await self._dispatch(71, b"\x00\x00\x00\x01\x02")
        self.assertEqual(self.server.sent, [])

    async def test_op72_well_formed(self):
        """72 : u16 seul."""
        w = PacketWriter(72)
        w.write_u16(3)
        await self._dispatch(72, bytes(w._body))
        self.assertEqual(self.server.sent, [])

    async def test_op72_empty(self):
        """72 : corps vide → rejet propre."""
        await self._dispatch(72, b"")
        self.assertEqual(self.server.sent, [])

    async def test_op74_blob(self):
        """74 : u16 N + N× u8."""
        w = PacketWriter(74)
        w.write_u16(4).write_bytes(b"\xAA\xBB\xCC\xDD")
        await self._dispatch(74, bytes(w._body))
        self.assertEqual(self.server.sent, [])

    async def test_op74_empty_blob(self):
        """74 : N = 0 accepté."""
        w = PacketWriter(74)
        w.write_u16(0)
        await self._dispatch(74, bytes(w._body))
        self.assertEqual(self.server.sent, [])

    async def test_op74_truncated(self):
        """74 : blob tronqué → rejet propre."""
        w = PacketWriter(74)
        w.write_u16(10).write_bytes(b"ab")
        await self._dispatch(74, bytes(w._body))
        self.assertEqual(self.server.sent, [])

    async def test_op85_double_id(self):
        """85 : deux u32."""
        w = PacketWriter(85)
        w.write_u32(11).write_u32(22)
        await self._dispatch(85, bytes(w._body))
        self.assertEqual(self.server.sent, [])

    async def test_op85_truncated(self):
        """85 : un seul u32 → rejet propre."""
        await self._dispatch(85, b"\x00\x00\x00\x01")
        self.assertEqual(self.server.sent, [])

    async def test_op86_blob_flag(self):
        """86 : u16 N + N× u8 + u8 flag."""
        w = PacketWriter(86)
        w.write_u16(3).write_bytes(b"\x01\x02\x03").write_u8(1)
        await self._dispatch(86, bytes(w._body))
        self.assertEqual(self.server.sent, [])

    async def test_op86_missing_flag(self):
        """86 : flag manquant → rejet propre."""
        w = PacketWriter(86)
        w.write_u16(2).write_bytes(b"\x01\x02")
        await self._dispatch(86, bytes(w._body))
        self.assertEqual(self.server.sent, [])

    async def test_op93_u32(self):
        """93 : un u32."""
        w = PacketWriter(93)
        w.write_u32(7)
        await self._dispatch(93, bytes(w._body))
        self.assertEqual(self.server.sent, [])

    async def test_op93_truncated(self):
        """93 : moins de 4 octets → rejet propre."""
        await self._dispatch(93, b"\x00\x01")
        self.assertEqual(self.server.sent, [])

    async def test_all_decoded_no_crash_on_garbage(self):
        """Aucun des 10 opcodes ne crash sur un corps arbitraire court."""
        for op in DECODED_OPCODES:
            await self._dispatch(op, b"\x00\x01\x02")
        self.assertEqual(self.server.sent, [])


if __name__ == "__main__":
    unittest.main()
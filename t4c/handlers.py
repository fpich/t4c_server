"""Confirmed pre-session T4C 1.25 request handlers.

The legacy dispatcher accepts requests 14, 45, 65, 66, 90 and 91 before a
Players instance exists. Their roles and basic serialization were recovered
statically from the original T4C Server.exe.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
import logging
import re
from typing import TYPE_CHECKING

from .characters import PLAYER_FEMALE_PUPPET, PLAYER_PUPPET, START_POS, Character
from .items import EQUIPMENT_SLOT_ORDER, Inventory, Item, starting_inventory
from .codec import DecodedPacket, PacketReader, PacketWriter, T4CProtocolError
from .protocol import PacketID
from .session import SessionState
from . import world

if TYPE_CHECKING:
    from .server import T4CServerProtocol
    from .session import ClientSession

log = logging.getLogger("t4c.handlers")
PacketHandler = Callable[["T4CServerProtocol", "ClientSession", DecodedPacket], Awaitable[None]]


class PacketDispatcher:
    def __init__(self) -> None:
        self._handlers: dict[int, PacketHandler] = {}
        self.register(PacketID.REGISTER_ACCOUNT, handle_register_account)
        self.register(PacketID.GET_TIME, handle_get_time)
        self.register(PacketID.QUERY_SERVER_VERSION, handle_query_server_version)
        self.register(PacketID.MESSAGE_OF_THE_DAY, handle_motd)
        self.register(PacketID.QUERY_NAME_EXISTENCE, handle_query_name_existence)
        self.register(PacketID.QUERY_PATCH_SERVER_INFO, handle_query_patch_server_info)
        self.register(PacketID.AUTHENTICATE_SERVER_VERSION, handle_authenticate_server_version)
        self.register(PacketID.EXIT_GAME, handle_exit_game)
        self.register(PacketID.GET_PERSONAL_PC_LIST, handle_get_personal_pc_list)
        self.register(PacketID.CREATE_PLAYER, handle_create_player)
        self.register(PacketID.TOGGLE_PAGE, handle_toggle_page)
        self.register(PacketID.PUT_PLAYER_IN_GAME, handle_put_player_in_game)
        self.register(
            PacketID.FROM_PREINGAME_TO_INGAME,
            handle_from_preingame_to_ingame,
        )
        for move_id in MOVE_OFFSETS:
            self.register(move_id, handle_player_move)
        self.register(PacketID.GET_PLAYER_POS, handle_player_move)
        self.register(PacketID.DELETE_PLAYER, handle_delete_player)
        self.register(PacketID.GET_SKILL_LIST, handle_get_skill_list)
        self.register(
            PacketID.SEND_TRAIN_SKILL_LIST, handle_send_train_skill_list
        )
        self.register(PacketID.GET_NEAR_ITEMS, handle_get_near_items)
        self.register(
            PacketID.GET_ONLINE_PLAYER_LIST, handle_get_online_player_list
        )
        self.register(
            PacketID.MAX_CHARACTERS_PER_ACCOUNT_INFO,
            handle_max_characters_per_account_info,
        )
        self.register(PacketID.VIEW_BACKPACK, handle_view_backpack)
        self.register(PacketID.VIEW_EQUIPED, handle_view_equiped)
        self.register(PacketID.EQUIP_ITEM, handle_equip_item)
        self.register(PacketID.UNEQUIP_SLOT, handle_unequip_slot)
        self.register(PacketID.USE_ITEM, handle_use_item)
        self.register(PacketID.USE_SPELL_UNIT, handle_use_spell_unit)
        self.register(PacketID.USE_SKILL_UNIT, handle_use_skill_unit)
        self.register(PacketID.ITEM_NAME_REQUEST, handle_item_name_request)
        self.register(PacketID.LOCAL_TALK_REQUEST, handle_local_talk)
        self.register(PacketID.GET_CHATTER_USER_LIST, handle_get_chatter_user_list)
        self.register(
            PacketID.GET_CHATTER_CHANNEL_LIST, handle_get_chatter_channel_list
        )
        self.register(
            PacketID.PUPPET_INFORMATION, handle_puppet_information_request
        )
        self.register(PacketID.GET_STATUS, handle_get_status)
        self.register(PacketID.UNIT_TALK, handle_unit_talk_request)
        self.register(49, handle_chatter_message)
        self.register(29, handle_whisper_message)
        self.register(PacketID.DROP_ITEM, handle_drop_item)
        self.register(PacketID.PICKUP_UNIT, handle_pickup_unit)
        self.register(PacketID.BUY_ITEMS, handle_buy_items)
        self.register(PacketID.SELL_ITEMS, handle_sell_items)
        self.register(PacketID.ENTER_CHATTER_CHANNEL, handle_enter_chatter_channel)
        self.register(PacketID.LEAVE_CHATTER_CHANNEL, handle_leave_chatter_channel)
        self.register(
            PacketID.GET_PUBLIC_CHATTER_CHANNEL_LIST,
            handle_get_public_chatter_channel_list,
        )
        self.register(
            PacketID.TOGGLE_CHATTER_LISTENING, handle_toggle_chatter_listening
        )
        self.register(PacketID.GROUP_INVITE, handle_group_invite)
        self.register(PacketID.GROUP_JOIN, handle_group_join)
        self.register(PacketID.GROUP_LEAVE, handle_group_leave)
        self.register(PacketID.GROUP_DISBAND, handle_group_disband)
        self.register(PacketID.GROUP_AUTOSPLIT, handle_group_autosplit)
        self.register(35, handle_npc_name_request)
        self.register(PacketID.RETURN_TO_MENU, handle_return_to_menu)
        self.register(PacketID.ATTACK_RANGE, handle_attack_range)
        # Étape 37 : opcodes dont le format filaire est confirmé (RE) ;
        # décodage strict + log, sémantique serveur à confirmer par trace.
        self.register(28, handle_op28)
        self.register(36, handle_op36)
        self.register(54, handle_op54)
        self.register(58, handle_op58)
        self.register(71, handle_op71)
        self.register(72, handle_op72)
        self.register(74, handle_op74)
        self.register(85, handle_op85)
        self.register(86, handle_op86)
        self.register(93, handle_op93)
        # Handlers stub pour les paquets C2S identifiés RE mais non décodés
        for op in UNKNOWN_C2S_OPCODES:
            self.register(op, handle_unknown_packet)

    def register(self, packet_id: int, handler: PacketHandler) -> None:
        packet_id = int(packet_id)
        if not 0 <= packet_id <= 0xFFFF:
            raise ValueError("packet id must fit in u16")
        if packet_id in self._handlers:
            raise ValueError(f"handler already registered for 0x{packet_id:04X}")
        self._handlers[packet_id] = handler

    async def dispatch(
        self,
        server: "T4CServerProtocol",
        session: "ClientSession",
        packet: DecodedPacket,
    ) -> bool:
        handler = self._handlers.get(packet.packet_id)
        if handler is None:
            return False
        await handler(server, session, packet)
        return True


def _ensure_consumed(reader: PacketReader, packet_id: int) -> None:
    if reader.remaining:
        log.debug(
            "packet %d has %d trailing byte(s) after known fields",
            packet_id,
            reader.remaining,
        )


async def handle_register_account(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Request 14: account authentication (pas d'inscription).

    Confirmed request body:
        u8 account_len, account bytes,
        u8 password_len, password bytes,
        i16 field_1, i16 field_2

    Confirmed response body (capturé sur le fil du binaire original 1.25) :
        u8 result, u16 BE len, message cp1252
      - succès (compte+mot de passe valides) : result 0, "Bienvenue à Prophétie!"
      - compte existant, mot de passe faux   : result 1, "Connexion refusée (mot de passe incorrect?)."
      - compte inconnu (ou vide)             : result 1, "Cet utilisateur n'existe pas ou est invalide."

    L'original n'auto-inscrit PAS les comptes inconnus sur ce paquet :
    l'authentification se fait contre la table T4Cusers de la base ODBC.
    """
    session.auth_requests += 1
    reader = PacketReader(packet.body)
    try:
        account = reader.read_pascal_u8_text()
        password = reader.read_pascal_u8_text()
        field_1 = reader.read_i16()
        field_2 = reader.read_i16()
    except T4CProtocolError as exc:
        log.warning("malformed request 14 from %s: %s", session.address, exc)
        return

    _ensure_consumed(reader, packet.packet_id)
    cfg = server.config
    # Messages exacts du binaire original 1.25 (capturés sur le fil, cp1252).
    MSG_WELCOME = "Bienvenue à Prophétie!"
    MSG_BAD_PASSWORD = "Connexion refusée (mot de passe incorrect?)."
    MSG_UNKNOWN_ACCOUNT = "Cet utilisateur n'existe pas ou est invalide."

    if server.persistence is not None and account:
        # Authentification réelle contre T4Cusers, comme l'original : pas
        # d'auto-inscription, un compte inconnu est refusé.
        if not server.persistence.account_exists(account):
            result, message = 1, MSG_UNKNOWN_ACCOUNT
        elif not server.persistence.check_password(account, password):
            result, message = 1, MSG_BAD_PASSWORD
        else:
            result, message = 0, MSG_WELCOME
    elif not account:
        result, message = 1, MSG_UNKNOWN_ACCOUNT
    elif cfg.accept_any_login:
        # Mode dev sans base : tout compte non vide est accepté.
        result, message = 0, MSG_WELCOME
    elif account != cfg.account:
        result, message = 1, MSG_UNKNOWN_ACCOUNT
    elif password != cfg.password:
        result, message = 1, MSG_BAD_PASSWORD
    else:
        result, message = 0, MSG_WELCOME

    response = PacketWriter(PacketID.REGISTER_ACCOUNT)
    response.write_u8(result).write_text(message)
    if result == 0:
        session.state = SessionState.AUTHENTICATED
        session.account = account
        session.client_field_1 = field_1
        session.client_field_2 = field_2
        log.info(
            "AUTH compte accepté=%r client=%s champs=(%d,%d)",
            account,
            session.address,
            field_1,
            field_2,
        )
    else:
        log.info("AUTH compte refusé=%r client=%s (%s)", account, session.address, message)

    server.send_packet(session.address, response)


async def handle_get_time(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Request 45: server/game time query.

    Réponse de l'original (décodage IncTime @ 0x488AF0, échantillon fil
    ``0c 32 0e 00 02 06 07 cd``) : six champs u8 puis l'année en u16 BE, dans
    l'ordre sec, min, hour, **week**, day, month, year — horloge de jeu du
    binaire (seed 2 juillet 1997 07:00:00, ~20 Hz), pas l'heure système.
    """
    sec, minute, hour, week, day, month, year = server.game_clock.wire_fields()
    response = PacketWriter(PacketID.GET_TIME)
    response.write_u8(sec)
    response.write_u8(minute)
    response.write_u8(hour)
    response.write_u8(week)
    response.write_u8(day)
    response.write_u8(month)
    response.write_u16(year & 0xFFFF)
    server.send_packet(session.address, response)


async def handle_query_server_version(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Request 65: server version plus configured endpoint list."""
    cfg = server.config
    response = PacketWriter(PacketID.QUERY_SERVER_VERSION)
    response.write_u32(cfg.server_version & 0xFFFFFFFF)
    response.write_u16(len(cfg.server_endpoints))
    for endpoint in cfg.server_endpoints:
        response.write_u16(endpoint.port or 11679)
        response.write_text(endpoint.host)
    server.send_packet(session.address, response)


async def handle_motd(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Request 66: Message Of The Day, returned as one CString."""
    session.motd_requests += 1
    response = PacketWriter(PacketID.MESSAGE_OF_THE_DAY)
    response.write_text(server.config.motd)
    server.send_packet(session.address, response)
    if session.state is SessionState.NEW:
        session.state = SessionState.FRONTEND
    log.info(
        "AMORÇAGE MOTD envoyé client=%s requêtes=%d -> état=%s; "
        "attente de l’action du client (généralement 91/14)",
        session.address,
        session.motd_requests,
        session.state.name,
    )


def _name_is_syntactically_valid(name: str) -> bool:
    # This is intentionally conservative and replaceable. The packet semantics
    # (2 invalid / 1 exists / 0 available) are confirmed; the complete original
    # Character::IsNameValid policy will be recovered separately.
    return bool(re.fullmatch(r"[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ '\-]{1,23}", name))


async def handle_query_name_existence(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Request 90: query whether a character name is usable.

    Confirmed response codes from the original callback:
      0 = syntactically valid and not found
      1 = name already exists
      2 = invalid name / invalid request
    """
    reader = PacketReader(packet.body)
    try:
        name = reader.read_text()
    except T4CProtocolError:
        result = 2
    else:
        _ensure_consumed(reader, packet.packet_id)
        if not _name_is_syntactically_valid(name):
            result = 2
        elif name.casefold() in server.reserved_names:
            result = 1
        else:
            result = 0

    response = PacketWriter(PacketID.QUERY_NAME_EXISTENCE)
    response.write_u8(result)
    server.send_packet(session.address, response)


async def handle_query_patch_server_info(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Request 91: patch/update server metadata.

    The original reply is: u32 version, four CStrings, u16 default language.
    """
    session.patch_info_requests += 1
    cfg = server.config
    response = PacketWriter(PacketID.QUERY_PATCH_SERVER_INFO)
    response.write_u32(cfg.server_version & 0xFFFFFFFF)
    response.write_text(cfg.patch_info_1)
    response.write_text(cfg.patch_info_2)
    response.write_text(cfg.patch_info_3)
    response.write_text(cfg.patch_info_4)
    response.write_u16(cfg.default_language & 0xFFFF)
    server.send_packet(session.address, response)
    if session.state is SessionState.NEW:
        session.state = SessionState.FRONTEND
    log.info(
        "AMORÇAGE infos patch envoyées client=%s requêtes=%d état=%s",
        session.address,
        session.patch_info_requests,
        session.state.name,
    )


async def handle_authenticate_server_version(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Request 99: authenticate the game protocol/client version.

    Recovered from the original 1.25-era T4C Server.exe:
      request body  = u32 client version
      response body = u32 1 when it exactly matches the configured version,
                      u32 0 otherwise

    The real 1.25 French client captured during bring-up sends 125 (0x7D).
    """
    session.version_auth_requests += 1
    reader = PacketReader(packet.body)
    try:
        client_version = reader.read_u32()
    except T4CProtocolError as exc:
        log.warning("malformed request 99 from %s: %s", session.address, exc)
        return

    _ensure_consumed(reader, packet.packet_id)
    accepted = client_version == (server.config.protocol_version & 0xFFFFFFFF)
    session.client_protocol_version = client_version
    session.protocol_version_accepted = accepted

    response = PacketWriter(PacketID.AUTHENTICATE_SERVER_VERSION)
    response.write_u32(1 if accepted else 0)
    server.send_packet(session.address, response)

    log.info(
        "VERSION client=%u attendue=%u acceptée=%s pair=%s",
        client_version,
        server.config.protocol_version,
        accepted,
        session.address,
    )


async def handle_exit_game(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 20 : quitter le personnage / revenir à un état sans personnage actif.

    Le handler du serveur 1.25 original ne renvoie pas de paquet applicatif au
    demandeur. Il marque la sortie et, si un personnage était réellement dans
    le monde, diffuse sa disparition aux autres joueurs. Le transport SAFE a
    déjà été acquitté par la couche UDP avant d'arriver ici.

    Dans notre phase menu juste après le paquet 99, cette requête sert donc de
    remise à zéro propre : le compte reste authentifié, mais aucun personnage
    n'est considéré actif.
    """
    session.exit_game_requests += 1
    # Diffusion multi-joueurs : les autres sessions voient le joueur disparaître
    # (paquet 11) avant la remise à zéro de la session.
    if session.state is SessionState.IN_WORLD:
        world.broadcast_object_removed(server, session)
    # Persistance des stats courantes (HP/mana/or/XP) à la sortie du monde.
    _persist_character_stats(server, session)
    if server.persistence is not None and session.account:
        server.persistence.mark_offline(session.account)
    if packet.body:
        log.debug(
            "requête 20 avec %d octet(s) inattendu(s) client=%s corps=%s",
            len(packet.body),
            session.address,
            packet.body.hex(" "),
        )

    session.active_character = None
    session.state = SessionState.CHARACTER_MENU
    log.info(
        "MENU sortie personnage client=%s requêtes=%d -> état=%s; "
        "aucune réponse applicative (comportement 1.25 original)",
        session.address,
        session.exit_game_requests,
        session.state.name,
    )


async def handle_get_personal_pc_list(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 26 : liste des personnages du compte.

    Le serveur original envoie d'abord le paquet 103 (nombre maximal de
    personnages par compte) pour piloter l'option « Nouveau personnage »,
    puis sérialise la liste ainsi :
      u8 count
      répété count fois : u8 name_len, name, i16 race, i16 level
    """
    session.character_list_requests += 1
    if packet.body:
        log.debug(
            "requête 26 de %s avec %d octet(s) inattendu(s) : %s",
            session.address,
            len(packet.body),
            packet.body.hex(" "),
        )
    max_writer = PacketWriter(PacketID.MAX_CHARACTERS_PER_ACCOUNT_INFO)
    max_writer.write_u8(server.characters.max_per_account)
    server.send_packet(session.address, max_writer)
    characters = (
        server.characters.characters(session.account) if session.account else []
    )
    response = PacketWriter(PacketID.GET_PERSONAL_PC_LIST)
    response.write_u8(len(characters))
    for character in characters:
        encoded = character.name.encode("cp1252")
        response.write_u8(len(encoded)).write_bytes(encoded)
        response.write_i16(character.race)
        response.write_i16(character.level)
    server.send_packet(session.address, response)
    log.info(
        "PERSONNAGES client=%s compte=%r nombre=%d max=%d requêtes=%d",
        session.address,
        session.account,
        len(characters),
        server.characters.max_per_account,
        session.character_list_requests,
    )


async def handle_max_characters_per_account_info(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 103 : nombre maximal de personnages par compte (u8)."""
    response = PacketWriter(PacketID.MAX_CHARACTERS_PER_ACCOUNT_INFO)
    response.write_u8(server.characters.max_per_account)
    server.send_packet(session.address, response)


async def handle_create_player(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 25 : création d'un personnage.

    Format confirmé depuis le gestionnaire RQ_CreatePlayer original :
      requête  = 6 × u8 réponses du questionnaire, u8 name_len, name
      réponse  = u8 résultat, puis Character::packet_stats :
                 i8 AGI, i8 END, i8 INT, i8 luck, i8 STR, i8 wil, i8 WIS,
                 i32 max HP, i32 HP, i16 max mana, i16 mana
    Le résultat 0 est la branche succès du serveur original ; les autres
    valeurs signalent les échecs de création (état, nom, quota).
    """
    session.create_player_requests += 1
    reader = PacketReader(packet.body)
    try:
        answers = tuple(reader.read_u8() for _ in range(6))
        name = reader.read_pascal_u8_text()
    except T4CProtocolError as exc:
        log.warning("requête 25 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    result = 0
    # Trace réelle (VM, étape 7 révisée) : le client envoie le 25 alors que la
    # session est AUTHENTICATED — le passage en CHARACTER_MENU (paquet 20)
    # est automatique et silencieux côté client. On accepte la création dès
    # que le compte est authentifié ; refus seulement sans compte.
    if not session.account:
        result = 1
    elif session.state not in (SessionState.AUTHENTICATED, SessionState.CHARACTER_MENU):
        result = 1
    elif not _name_is_syntactically_valid(name):
        result = 2
    elif (
        server.characters.name_exists(name)
        or name.casefold() in server.reserved_names
    ):
        result = 3
    elif (
        len(server.characters.characters(session.account))
        >= server.characters.max_per_account
    ):
        result = 4
    character = None
    if result == 0:
        # Apparence : confirmée dans Character::CreateCharacter original.
        # Les réponses 0-4 (guerrier/mage/voleur/prêtre/normal) pondèrent
        # l'apparence ; la réponse 5 est le genre (GENDER_MALE=0? -> selon
        # la trace, réponse 5 = 1 dans les deux runs). Le client 1.25 FR
        # envoie : 01 02 00 00 01 00 (run 22:01) — réponse[5]=0 => homme.
        gender = answers[5] if len(answers) > 5 else 0
        appearance = (
            PLAYER_FEMALE_PUPPET if gender == 1 else PLAYER_PUPPET
        )
        from .spells import STARTER_SPELLS

        character = Character(name=name, race=appearance, answers=answers, spells=tuple(STARTER_SPELLS))
        if not server.characters.create(session.account, character):
            result = 3
            character = None
        elif server.persistence is not None:
            server.persistence.save_character(session.account, character)
    response = PacketWriter(PacketID.CREATE_PLAYER)
    response.write_u8(result)
    if character is not None:
        session.active_character = character.name
        response.write_i8(character.agi)
        response.write_i8(character.end)
        response.write_i8(character.intelligence)
        response.write_i8(0)
        response.write_i8(character.strength)
        response.write_i8(0)
        response.write_i8(character.wisdom)
        response.write_i32(character.max_hp)
        response.write_i32(character.hp)
        response.write_i16(character.max_mana)
        response.write_i16(character.mana)
    server.send_packet(session.address, response)
    log.info(
        "CRÉATION nom=%r compte=%r résultat=%d client=%s",
        name,
        session.account,
        result,
        session.address,
    )


async def handle_toggle_page(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 89 (RQ_TogglePage) : bascule d'affichage d'une page.

    Confirmé depuis le gestionnaire original : un seul u8 d'état, le serveur
    n'envoie aucune réponse applicative (l'ACK transport suffit).
    """
    session.toggle_page_requests += 1
    reader = PacketReader(packet.body)
    try:
        new_state = reader.read_u8()
    except T4CProtocolError as exc:
        log.warning("requête 89 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    session.page_toggled = bool(new_state)
    log.info(
        "PAGE bascule client=%s état=%s requêtes=%d (aucune réponse applicative)",
        session.address,
        session.page_toggled,
        session.toggle_page_requests,
    )


def _write_ingame_stats(
    writer: "PacketWriter",
    character: "Character",
    unit_id: int,
    x: int = START_POS[0],
    y: int = START_POS[1],
    world: int = START_POS[2],
) -> None:
    """Sérialise la charge utile de RQ_PutPlayerInGame (format original).

    u8 résultat, i32 ID unité, i16 X, i16 Y, i16 monde,
    i32 HP, i32 HP max, i16 mana, i16 mana max,
    i32 XP hi, i32 XP lo, i32 XP prochain niveau hi/lo,
    i16 STR, i16 END, i16 AGI, i16 wil, i16 WIS, i16 INT, i16 luck,
    heure (6 champs comme GET_TIME), i32 or, i16 niveau,
    i32 XP niveau précédent hi/lo.
    """
    from datetime import datetime

    now = datetime.now()
    writer.write_u8(0)  # résultat : 0 = chargé
    writer.write_i32(unit_id)
    writer.write_i16(x)
    writer.write_i16(y)
    writer.write_i16(world)
    writer.write_i32(character.hp)
    writer.write_i32(character.max_hp)
    writer.write_i16(character.mana)
    writer.write_i16(character.max_mana)
    xp64 = character.xp & 0xFFFFFFFFFFFFFFFF
    writer.write_i32((xp64 >> 32) & 0xFFFFFFFF)  # XP hi
    writer.write_i32(xp64 & 0xFFFFFFFF)           # XP lo
    writer.write_i32(0)  # XP prochain niveau hi (seuils non modélisés encore)
    writer.write_i32(0)  # XP prochain niveau lo
    writer.write_i16(character.strength)
    writer.write_i16(character.end)
    writer.write_i16(character.agi)
    writer.write_i16(character.willpower)  # wil
    writer.write_i16(character.wisdom)
    writer.write_i16(character.intelligence)
    writer.write_i16(character.luck)  # luck
    writer.write_i8(now.second)
    writer.write_i8(now.minute)
    writer.write_i8(now.hour)
    writer.write_i8(now.weekday())
    writer.write_i8(now.day)
    writer.write_i8(now.month)
    writer.write_i16(now.year)
    writer.write_i32(character.gold)  # or
    writer.write_i16(character.level)
    writer.write_i32(0)  # XP niveau précédent hi
    writer.write_i32(0)  # XP niveau précédent lo


async def handle_put_player_in_game(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 13 : charger un personnage et entrer en pré-jeu.

    Confirmé depuis AsyncRQFUNC_PutPlayerInGame original :
      requête  = u8 name_len, name
      réponse  = u8 résultat (0 = chargé), puis _write_ingame_stats
    En cas d'échec le serveur original n'envoie que l'u8 résultat non nul.
    """
    session.put_in_game_requests += 1
    reader = PacketReader(packet.body)
    try:
        name = reader.read_pascal_u8_text()
    except T4CProtocolError as exc:
        log.warning("requête 13 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    character = None
    if session.account:
        for candidate in server.characters.characters(session.account):
            if candidate.name.casefold() == name.casefold():
                character = candidate
                break
    if character is None:
        response = PacketWriter(PacketID.PUT_PLAYER_IN_GAME)
        response.write_u8(1)  # échec de chargement
        server.send_packet(session.address, response)
        log.info(
            "MONDE chargement refusé nom=%r compte=%r client=%s",
            name,
            session.account,
            session.address,
        )
        return
    session.active_character = character.name
    session.unit_id = server.next_unit_id
    server.next_unit_id += 1
    session.state = SessionState.PRE_INGAME
    # Inventaire : chargé depuis la persistance, sinon inventaire de création.
    session.inventory = None
    _session_inventory(server, session)
    # Position de départ officielle (Character.cpp:117) ; remplacée par la
    # position persistée si elle existe. (0,0,0) est hors carte -> crash
    # du client à l'affichage du monde.
    session.pos_x, session.pos_y, session.pos_world = START_POS
    if server.persistence is not None:
        pos = server.persistence.position(character.name)
        if pos is not None:
            session.pos_x, session.pos_y, session.pos_world = pos
    # Une position persistée hors bornes (ex. y négatif d'une session
    # précédente) est invalide pour le client : x/y sont lus en u16 et
    # bornés à 0x0C00. On recale sur la position de départ officielle.
    # Une position trop éloignée de LightHaven (START_POS) est également
    # recalée : la carte du client n'a de terres qu'autour des zones
    # habitées — ailleurs c'est de l'eau, et les PNJ n'y sont pas.
    # Tolérance large (±0x400) autour de la position de départ officielle.
    near_start = (
        abs(session.pos_x - START_POS[0]) <= 0x400
        and abs(session.pos_y - START_POS[1]) <= 0x400
    )
    if not (
        0 <= session.pos_x <= 0x0C00
        and 0 <= session.pos_y <= 0x0C00
        and near_start
    ):
        log.warning(
            "position persistée hors zone (%d,%d) -> retour à START_POS",
            session.pos_x,
            session.pos_y,
        )
        session.pos_x, session.pos_y, session.pos_world = START_POS
    response = PacketWriter(PacketID.PUT_PLAYER_IN_GAME)
    _write_ingame_stats(
        response,
        character,
        session.unit_id,
        session.pos_x,
        session.pos_y,
        session.pos_world,
    )
    server.send_packet(session.address, response)
    # Désassemblage 1.25 : AsyncRQFUNC_PutPlayerInGame (@ 0x47b48d) envoie
    # UNIQUEMENT la réponse 13 — pas de puppet. Le puppet (68) n'est envoyé
    # que par packet_inview_units quand des unités sont en vue.
    log.info(
        "MONDE personnage chargé nom=%r compte=%r ID=%d client=%s -> %s",
        character.name,
        session.account,
        session.unit_id,
        session.address,
        session.state.name,
    )


async def handle_from_preingame_to_ingame(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 46 : confirmation d'entrée en jeu.

    Confirmé depuis RQFUNC_FromPreInGameToInGame original : la réponse est
    u8 résultat (0 = OK, 1 = déjà en jeu). La liste des unités en vue
    (packet_inview_units) est vide dans notre monde de développement,
    le serveur original n'envoie alors que l'u8 résultat.
    """
    session.enter_world_requests += 1
    result = 0
    if session.state is SessionState.PRE_INGAME:
        session.state = SessionState.IN_WORLD
        # Flux authentique du binaire 1.25 (RQFUNC_FromPreInGameToInGame
        # @ 0x47b750) : après PutPlayerInGame réussi ->
        #   1. PacketStatus envoyé           [0x41f5a0 puis SendPlayerMessage]
        #   2. si apparence == 10011/10012 (puppet) : PacketPuppetInfo envoyé
        #      puis BroadcastPopup          [0x40faf0]
        #   3. réponse 46 (u8 résultat)
        character = None
        if session.account:
            for candidate in server.characters.characters(session.account):
                if candidate.name == session.active_character:
                    character = candidate
                    break
        if character is not None:
            status_writer = _write_status(character)
            server.send_packet(session.address, status_writer)
            if character.race in (10011, 10012):
                # Client (binaire @0x49E0AF) : u32 ID puis EXACTEMENT 8×u16
                # (8 lectures @0x49E0C9..0x49E11C). 9 champs désalignaient
                # le parseur (2 octets de trop).
                puppet = PacketWriter(PacketID.PUPPET_INFORMATION)
                puppet.write_i32(session.unit_id or 0)
                # RE Character::PacketPuppetInfo @0x41FB70 : chaque champ u16
                # est l'APPARENCE d'un item équipé (virtual GetAppearance par
                # slot d'équipement, 0 si vide). C'est l'équipement qui
                # habille le modèle 3D — les apparences d'objets (ex. épée=1,
                # pantalon=262, veste=263) se retrouvent ici.
                for appearance in world.puppet_appearances(server, session):
                    puppet.write_i16(appearance)
                server.send_packet(session.address, puppet)
                log.info(
                    "PUPPET envoyé au 46 (apparence=%d) client=%s",
                    character.race,
                    session.address,
                )
        # Monde multi-joueurs : le nouveau joueur reçoit les unités déjà en
        # jeu (paquet 16), et les joueurs en vue le voient apparaître
        # (paquet 0x2714).
        world.send_inview_units(server, session)
        world.broadcast_unit_popup(server, session)
        # Présence + messages hors ligne livrés à l'entrée en monde.
        if server.persistence is not None and session.account:
            server.persistence.mark_online(session.account, character.name if character else "")
            for sender_name, message in server.persistence.pending_offline_messages(
                session.account
            ):
                world.send_server_message(
                    server, session, f"[{sender_name}] {message}"
                )
    elif session.state is SessionState.IN_WORLD:
        result = 1
    else:
        result = 1
    response = PacketWriter(PacketID.FROM_PREINGAME_TO_INGAME)
    response.write_u8(result)
    server.send_packet(session.address, response)
    log.info(
        "MONDE entrée en jeu client=%s perso=%r résultat=%d -> %s",
        session.address,
        session.active_character,
        result,
        session.state.name,
    )


# Directions de RQ_PlayerMove (tfc_main.h / DIR::MOVE originaux).
# Le monde 2D de T4C : X croît vers l'est, Y croît vers le sud.
MOVE_OFFSETS: dict[int, tuple[int, int]] = {
    int(PacketID.MOVE_NORTH): (0, -1),
    int(PacketID.MOVE_NORTH_EAST): (1, -1),
    int(PacketID.MOVE_EAST): (1, 0),
    int(PacketID.MOVE_SOUTH_EAST): (1, 1),
    int(PacketID.MOVE_SOUTH): (0, 1),
    int(PacketID.MOVE_SOUTH_WEST): (-1, 1),
    int(PacketID.MOVE_WEST): (-1, 0),
    int(PacketID.MOVE_NORTH_WEST): (-1, -1),
}


async def handle_player_move(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requêtes 1-9 (RQ_PlayerMove / RQ_GetPlayerPos).

    Confirmé depuis RQFUNC_PlayerMove original :
      - 9 (position) : réponse i16 X, i16 Y, i16 monde, sans condition d'état.
      - 1-8 (mouvements) : uniquement si le joueur est en jeu ; le serveur
        original envoie les objets périphériques (rien dans notre monde vide)
        puis l'événement __EVENT_OBJECT_MOVED (id 1) : i16 X, i16 Y puis les
        informations de l'unité. Notre monde de développement n'ayant ni carte
        ni collisions, tout déplacement est accepté.
    """
    if packet.packet_id == int(PacketID.GET_PLAYER_POS):
        response = PacketWriter(PacketID.GET_PLAYER_POS)
        response.write_i16(session.pos_x)
        response.write_i16(session.pos_y)
        response.write_i16(session.pos_world)
        server.send_packet(session.address, response)
        log.debug(
            "POSITION client=%s (%d,%d,%d)",
            session.address,
            session.pos_x,
            session.pos_y,
            session.pos_world,
        )
        return
    if session.state is not SessionState.IN_WORLD:
        return
    # PLAN 5.3 : cadence de mouvement. Le client normal émet ~1 mouvement par
    # case (~3-4/s). Au-delà de 10 mouvements/s (fenêtre glissante 1 s), on
    # ignore la requête (anti-triche minimal, sans bloquer le client légal).
    import time as _time

    now = _time.monotonic()
    session.move_timestamps = [t for t in session.move_timestamps if now - t < 1.0]
    if len(session.move_timestamps) >= server.config.max_moves_per_second:
        log.warning(
            "MOUVEMENT cadence trop élevée (>=10/s) ignoré client=%s",
            session.address,
        )
        return
    session.move_timestamps.append(now)
    old_x, old_y = session.pos_x, session.pos_y
    dx, dy = MOVE_OFFSETS[packet.packet_id]
    new_x = max(0, min(session.pos_x + dx, 0x0C00))
    new_y = max(0, min(session.pos_y + dy, 0x0C00))
    # Collisions (PLAN 2.1) : WorldMap::GetCollisionPos original. Si la case
    # cible n'est pas franchissable, le déplacement est refusé : aucun paquet
    # 1 n'est émis, le client reste sur sa prédiction locale.
    if not server.world_map.is_walkable(new_x, new_y, session.pos_world):
        log.info(
            "MOUVEMENT refusé (collision) client=%s perso=%r (%d,%d)->(%d,%d)",
            session.address, session.active_character, old_x, old_y, new_x, new_y,
        )
        return
    session.pos_x = new_x
    session.pos_y = new_y
    # Bornes acceptées par le client : x/y en u16 et comparés à 0x0C00
    # (handler paquet 9 @0x49AB44 ; paquet 13 lit x/y en u16). Une position
    # négative sérialisée en u16 (ex. -3 -> 0xFFFD) fait crasher le client
    # au chargement du monde.
    session.pos_x = max(0, min(session.pos_x, 0x0C00))
    session.pos_y = max(0, min(session.pos_y, 0x0C00))
    if server.persistence is not None and session.active_character:
        server.persistence.save_position(
            session.active_character, session.pos_x, session.pos_y, session.pos_world
        )
    # Flux original du mouvement (RQFUNC_PlayerMove) :
    #   1. packet_peripheral_units(nouvelle pos) si unités -> envoi (monde vide : non)
    #   2. << __EVENT_OBJECT_MOVED(1), << X, << Y,
    #      PUIS PacketUnitInformation(self) — SANS lui le client crashe
    #      en parsant la suite du paquet !
    event = PacketWriter(1)
    event.write_i16(session.pos_x)
    event.write_i16(session.pos_y)
    # PacketUnitInformation (binaire 0x48f560) :
    #   i16 apparence, i32 ID, i8 radiance, i8 statut, i8 %HP
    event.write_i16(10011)            # apparence __PLAYER_PUPPET
    event.write_i32(session.unit_id or 0)
    event.write_i8(0)                 # radiance
    event.write_i8(0)                 # statut
    event.write_i8(100)               # %HP
    server.send_packet(session.address, event)
    # PLAN 2.4 : entrée/sortie du rayon de vue (popup 0x2714 / retrait 11)
    # pour le joueur qui bouge ET pour les autres joueurs qui le voient.
    world.sync_view_on_move(server, session, old_x, old_y)
    # Diffusion multi-joueurs : les autres sessions en vue voient le mouvement.
    world.broadcast_object_moved(server, session)
    session.move_requests += 1
    log.info(
        "MOUVEMENT client=%s perso=%r -> (%d,%d,%d) requêtes=%d",
        session.address,
        session.active_character,
        session.pos_x,
        session.pos_y,
        session.pos_world,
        session.move_requests,
    )


async def handle_get_skill_list(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 39 : liste des compétences du personnage.

    Format confirmé depuis Character::PacketSkills original :
      i16 nombre (compétences spéciales + attaque + esquive),
      puis par entrée : i16 skillID, i8 type, i16 valeur, i16 valeur vraie,
      CString nom, CString description.
    Le monde de développement n'a pas de compétences apprises : on envoie
    les deux entrées de base (attaque et esquive) que l'original ajoute
    toujours, avec les valeurs du personnage.
    """
    session.skill_list_requests += 1
    # Désassemblage binaire 1.25 (Character::PacketSkills @ 0x41eeb3) :
    #   << 39, << (count+2), puis par entrée : << skillID, << char 0,
    #   << valeur, << valeur vraie, << CString nom, << CString desc.
    # SkillListing.h : __SKILL_DODGE = 11, __SKILL_ATTACK = 12
    # (les deux entrées de base ALWAYS envoyées par l'original).
    response = PacketWriter(PacketID.GET_SKILL_LIST)
    response.write_i16(2)  # attaque + esquive, aucune compétence apprise
    # attaque (__SKILL_ATTACK = 12)
    response.write_i16(12)
    response.write_i8(0)
    response.write_i16(10)
    response.write_i16(10)
    response.write_text("Attaque")
    response.write_text("Capacite d'attaque au corps a corps.")
    # esquive (__SKILL_DODGE = 11)
    response.write_i16(11)
    response.write_i8(0)
    response.write_i16(10)
    response.write_i16(10)
    response.write_text("Esquive")
    response.write_text("Capacite a esquiver les coups.")
    server.send_packet(session.address, response)
    log.info("COMPÉTENCES client=%s nombre=2", session.address)


async def handle_send_train_skill_list(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 40 : compétences entraînables.

    Format confirmé par le handler client @0x4994E0 :
      u16 context (points de compétence), u16 count,
      puis par entrée : u8 flags, u16 skillId, u16 valueA, u16 valueB,
      u32 costOrValue, CString name.
    Aucun PNJ entraîneur dans le monde : count = 0.
    """
    session.train_skill_requests += 1
    response = PacketWriter(PacketID.SEND_TRAIN_SKILL_LIST)
    response.write_i16(15)   # points de compétence (défaut création original)
    response.write_i16(0)    # aucune compétence entraînable
    server.send_packet(session.address, response)
    log.info("ENTRAINEMENT liste vide client=%s", session.address)


async def handle_get_near_items(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 60 : objets au sol à proximité. Monde vide : rien.

    L'original appelle packet_inview_units puis envoie RQ_GetNearItems
    sans corps supplémentaire quand il n'y a rien ; notre monde de
    développement ne contient aucun objet.
    """
    session.near_items_requests += 1
    # Flux exact de l'original (RQFUNC_GetNearItems, TFCMessagesHandler) :
    # 1) packet_inview_units -> événement __EVENT_OBJECT_APPEARED_LIST (16) :
    #    i16 nombre d'unités, puis par unité i16 X, i16 Y + informations.
    #    Monde vide : nombre = 0 — mais l'événement DOIT partir,
    #    sinon le client reste sur écran noir au chargement (commentaire
    #    original : 'Sends this to ensure player wont get stuck in a
    #    black screen when loading').
    # 2) puis le corps du 60 lui-même.
    # Désassemblage du binaire 1.25 (RQFUNC_GetNearItems @ 0x483530) :
    #   read = packet_inview_units(WL, packet, range=0x14, self)
    #   si read <= 0 : packet.Destroy(); packet << 60 (corps vide)
    #   SendPlayerMessage(packet)
    # Le paquet 16 n'est envoyé QUE si des unités existent autour.
    world.send_inview_units(server, session, only_if_nonempty=True)
    response = PacketWriter(PacketID.GET_NEAR_ITEMS)
    server.send_packet(session.address, response)
    log.info("VUE 60 renvoyé (16 si unités en vue) client=%s", session.address)


async def handle_get_online_player_list(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 62 : liste des joueurs en ligne (RQ_GetOnlinePlayerList).

    Format confirmé côté client @0x49DD27 (HandleOnlinePlayerList) :
      u16 count, puis par joueur : CString s1, CString s2
      (deux colonnes UI : nom du personnage et compte).
    """
    session.online_list_requests += 1
    online = [
        other
        for other in server.sessions.values()
        if other.state is SessionState.IN_WORLD and other.active_character
    ]
    response = PacketWriter(PacketID.GET_ONLINE_PLAYER_LIST)
    response.write_u16(len(online))
    for other in online:
        response.write_text(other.active_character or "")
        response.write_text(other.account or "")
    server.send_packet(session.address, response)
    log.info(
        "JOUEURS EN LIGNE nombre=%d client=%s", len(online), session.address
    )


async def handle_delete_player(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 15 : suppression d'un personnage.

    Confirmé depuis RQFUNC_DeletePlayer / AsyncRQFUNC_DeletePlayer :
      requête  = u8 name_len, name
      réponse  = u8 résultat de DeleteCharacter (0 = supprimé)

    Trace réelle : le client envoie le 15 après un clic sur le personnage
    (probablement le bouton Supprimer de l'écran de sélection). La
    suppression est implémentée : le personnage est retiré du compte,
    effacé de la persistance, et la liste renvoyée ensuite n'en contient
    plus.
    """
    session.delete_player_requests += 1
    reader = PacketReader(packet.body)
    try:
        name = reader.read_pascal_u8_text()
    except T4CProtocolError as exc:
        log.warning("requête 15 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    deleted = False
    if session.account:
        characters = server.characters.characters(session.account)
        for candidate in characters:
            if candidate.name.casefold() == name.casefold():
                characters.remove(candidate)
                deleted = True
                break
        if deleted and server.persistence is not None:
            server.persistence.delete_character(name)
    response = PacketWriter(PacketID.DELETE_PLAYER)
    response.write_u8(0 if deleted else 1)
    server.send_packet(session.address, response)
    log.info(
        "SUPPRESSION nom=%r compte=%r résultat=%s client=%s",
        name,
        session.account,
        "supprimé" if deleted else "introuvable",
        session.address,
    )


def _write_status(character: "Character") -> "PacketWriter":
    """Sérialise PacketStatus (paquet 43) — format Character::PacketStatus original.

    Ordre confirmé : i32 HP, i32 maxHP, i16 mana, i16 maxMana,
    i32 XP hi/lo, i16 AC + trueAC, i16 STR/END/AGI/wil/WIS/INT/LCK,
    i16 points de stats, i16 true STR/END/AGI/wil/WIS/INT/LCK,
    i16 niveau, i16 points de compét., i16 poids, i16 max poids, i16 karma,
    i16 trueMaxHP, i16 pouvoirs eau/terre/air/feu,
    i16 résistances eau/terre/air/feu,
    i16 true pouvoirs eau/terre/air/feu + light/dark,
    i16 true résistances eau/terre/air/feu + light/dark,
    i16 résistances light/dark.
    """
    w = PacketWriter(PacketID.GET_STATUS)
    w.write_i32(character.hp)
    w.write_i32(character.max_hp)
    w.write_i16(character.mana)
    w.write_i16(character.max_mana)
    xp64 = character.xp & 0xFFFFFFFFFFFFFFFF
    w.write_i32((xp64 >> 32) & 0xFFFFFFFF)  # XP hi
    w.write_i32(xp64 & 0xFFFFFFFF)           # XP lo
    for _ in range(2):  # AC + trueAC
        w.write_i16(0)
    w.write_i16(character.strength)
    w.write_i16(character.end)
    w.write_i16(character.agi)
    w.write_i16(character.willpower)  # wil
    w.write_i16(character.wisdom)
    w.write_i16(character.intelligence)
    w.write_i16(character.luck)  # luck
    w.write_i16(0)  # points de stats
    for v in (character.strength, character.end, character.agi,
              character.willpower, character.wisdom, character.intelligence,
              character.luck):
        w.write_i16(v)  # vraies stats
    w.write_i16(character.level)
    w.write_i16(15)   # points de compétences (défaut création original)
    w.write_i16(0)    # poids
    w.write_i16(100)  # max poids
    w.write_i16(0)    # karma
    w.write_i16(character.max_hp)  # trueMaxHP
    for _ in range(4):  # pouvoirs eau/terre/air/feu
        w.write_i16(0)
    for _ in range(4):  # résistances eau/terre/air/feu
        w.write_i16(0)
    for _ in range(6):  # true pouvoirs (4 éléments + light/dark)
        w.write_i16(0)
    for _ in range(6):  # true résistances
        w.write_i16(0)
    for _ in range(2):  # résistances light/dark
        w.write_i16(0)
    return w


async def handle_get_status(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 43 (en jeu) : statut complet du personnage (PacketStatus)."""
    character = None
    if session.account:
        for candidate in server.characters.characters(session.account):
            if candidate.name == session.active_character:
                character = candidate
                break
    if character is not None:
        server.send_packet(session.address, _write_status(character))
    log.info("STATUT renvoyé (demande en jeu) client=%s", session.address)


def _session_inventory(
    server: "T4CServerProtocol", session: "ClientSession"
) -> Inventory | None:
    """Inventaire du personnage actif (memoïsé dans la session).

    Persistance d'abord ; si le personnage n'a AUCUN item en base (première
    connexion), on lui sème l'inventaire de création et on le persiste.
    """
    if session.inventory is None and session.active_character:
        if server.persistence is not None:
            stored = server.persistence.inventory(session.active_character)
            if stored is not None and (stored.backpack or stored.equipment):
                session.inventory = stored
            else:
                session.inventory = starting_inventory()
                server.persistence.save_inventory(
                    session.active_character, session.inventory
                )
        else:
            session.inventory = starting_inventory()
    return session.inventory


def _persist_inventory(
    server: "T4CServerProtocol", session: "ClientSession"
) -> None:
    if (
        server.persistence is not None
        and session.active_character
        and session.inventory is not None
    ):
        server.persistence.save_inventory(session.active_character, session.inventory)


def _find_active_character(
    server: "T4CServerProtocol", session: "ClientSession"
) -> Character | None:
    """Personnage actif de la session (compte -> store -> nom)."""
    if not session.account:
        return None
    for candidate in server.characters.characters(session.account):
        if candidate.name == session.active_character:
            return candidate
    return None


def _persist_character_stats(
    server: "T4CServerProtocol", session: "ClientSession"
) -> None:
    """Sauvegarde HP/mana/or/XP/niveau du personnage actif (si persistant)."""
    character = _find_active_character(server, session)
    if server.persistence is not None and character is not None:
        server.persistence.save_stats(
            character.name,
            hp=character.hp,
            mana=character.mana,
            gold=character.gold,
            xp=character.xp,
            level=character.level,
        )


async def handle_view_backpack(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 18 : sac à dos.

    Format confirmé par le handler client @0x49A0B6 :
      u8 headerFlag, u32 headerValue, u16 count,
      puis par objet : u16 templateField, u32 unitId,
      u16 baseField, u32 quantity, u32 uniqueData.
    """
    inventory = _session_inventory(server, session)
    response = PacketWriter(PacketID.VIEW_BACKPACK)
    response.write_u8(0)     # headerFlag
    response.write_u32(0)    # headerValue
    items = list(inventory.backpack) if inventory else []
    response.write_i16(len(items))
    for item in items:
        template = item.template
        response.write_i16(template.appearance)  # templateField
        response.write_i32(item.unit_id)
        response.write_i16(template.base_field)
        response.write_i32(item.quantity)
        response.write_u32(0)   # uniqueData (non unique)
    server.send_packet(session.address, response)
    log.info(
        "SAC À DOS %d objet(s) client=%s", len(items), session.address
    )


# Ordre fixe des slots consommés par le handler client du paquet 19
# (@0x49942B) — doit être respecté à l'identique côté serveur.
EQUIPMENT_SLOT_ORDER = (0, 2, 3, 4, 6, 7, 8, 9, 11, 12, 14, 15, 1)


def _write_empty_equipment_slot(w: PacketWriter) -> None:
    """Une entrée d'équipement vide : tous champs à zéro + CString vide.
    Format PacketSingleEquip confirmé : u32 unitId, u16 templateField,
    u16 baseField, u16 quantity, u32 uniqueData, CString displayName.
    """
    w.write_u32(0)          # unitId = 0 => slot vide
    w.write_i16(0)          # templateField
    w.write_i16(0)          # baseField
    w.write_i16(0)          # quantity
    w.write_u32(0)          # uniqueData
    w.write_text("")        # displayName


def _write_equipment_slot(w: PacketWriter, item: Item | None) -> None:
    """Une entrée d'équipement (PacketSingleEquip confirmé) :
    u32 unitId, u16 templateField, u16 baseField, u16 quantity,
    u32 uniqueData, CString displayName. item=None => entrée vide.
    """
    if item is None:
        w.write_u32(0)
        w.write_i16(0)
        w.write_i16(0)
        w.write_i16(0)
        w.write_u32(0)
        w.write_text("")
        return
    template = item.template
    w.write_u32(item.unit_id)
    w.write_i16(template.appearance)
    w.write_i16(template.base_field)
    w.write_i16(item.quantity)
    w.write_u32(0)   # uniqueData (non unique)
    w.write_text(template.name)


async def handle_view_equiped(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 19 : équipement.

    Format confirmé par le handler client @0x49942B :
      u8 rangedAttack, puis 13 entrées dans l'ordre de slots fixe
      0,2,3,4,6,7,8,9,11,12,14,15,1.
    """
    inventory = _session_inventory(server, session)
    response = PacketWriter(PacketID.VIEW_EQUIPED)
    response.write_u8(0)    # rangedAttack
    equipped = inventory.equipment if inventory else {}
    for slot in EQUIPMENT_SLOT_ORDER:
        _write_equipment_slot(response, equipped.get(slot))
    server.send_packet(session.address, response)
    log.info(
        "ÉQUIPÉ %d slot(s) occupé(s) client=%s", len(equipped), session.address
    )


async def handle_get_chatter_user_list(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 50 (serveur @0x481940) : utilisateurs d'un canal de chat.

    Corps : CString channel. Réponse S2C 50 : CString channel, u16 count,
    puis par membre : CString userName, CString auxLabel, u8 listening.
    """
    reader = PacketReader(packet.body)
    try:
        channel = reader.read_text()
    except T4CProtocolError as exc:
        log.warning("requête 50 malformée de %s : %s", session.address, exc)
        return
    world.send_chatter_user_list(server, session, channel)
    log.info("CHAT utilisateurs canal=%r client=%s", channel, session.address)


async def handle_get_chatter_channel_list(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 75 : liste des canaux connus (S2C 75 avec flag d'écoute)."""
    world.send_channel_list(server, session)
    log.info("CHAT liste canaux client=%s", session.address)


async def handle_get_public_chatter_channel_list(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 52 (serveur @0x481C80, sans payload) : canaux publics -> S2C 75."""
    world.send_channel_list(server, session)
    log.info("CHAT canaux publics client=%s", session.address)


async def handle_enter_chatter_channel(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 48 (serveur @0x4813D0) : rejoindre un canal de chat.

    Corps : CString channel, CString keyOrPassword. Réponse S2C 48 : corps
    vide en cas de succès (le client ne consomme rien), CString d'erreur sinon.
    """
    reader = PacketReader(packet.body)
    try:
        channel = reader.read_text()
        key = reader.read_text()
    except T4CProtocolError as exc:
        log.warning("requête 48 malformée de %s : %s", session.address, exc)
        return
    joined = world.join_channel(server, session, channel, key)
    response = PacketWriter(PacketID.ENTER_CHATTER_CHANNEL)
    if joined is None:
        response.write_text("Mot de passe du canal invalide.")
    server.send_packet(session.address, response)
    if joined is not None:
        # Le client resynchronise la liste des canaux après une entrée.
        world.send_channel_list(server, session)
    log.info(
        "CHAT entrée canal=%r client=%s -> %s",
        channel, session.address, "ok" if joined else "refusé",
    )


async def handle_leave_chatter_channel(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 51 (serveur @0x481B20) : quitter un canal (CString channel)."""
    reader = PacketReader(packet.body)
    try:
        channel = reader.read_text()
    except T4CProtocolError as exc:
        log.warning("requête 51 malformée de %s : %s", session.address, exc)
        return
    world.leave_channel(server, session, channel)
    world.send_channel_list(server, session)
    log.info("CHAT sortie canal=%r client=%s", channel, session.address)


async def handle_toggle_chatter_listening(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 53 (serveur @0x481D70) : bascule d'écoute d'un canal.

    Corps : CString channel, u8 listening.
    """
    reader = PacketReader(packet.body)
    try:
        channel = reader.read_text()
        listening = reader.read_u8()
    except T4CProtocolError as exc:
        log.warning("requête 53 malformée de %s : %s", session.address, exc)
        return
    world.toggle_listening(session, channel, bool(listening))
    world.send_channel_list(server, session)
    log.info(
        "CHAT écoute canal=%r=%s client=%s", channel, bool(listening), session.address
    )


# -----------------------------------------------------------------------------
# Inventaire / équipement / sorts / skills — formats confirmés par RE client
# (docs/reverse-engineering/T4CClient-pseudo-code.c, sections 15-17).
# -----------------------------------------------------------------------------


async def handle_equip_item(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 21 (client @0x434C5A) : équiper un objet du sac.

    Corps confirmé : u32 itemUnitId.
    Aucun inventaire serveur pour l'instant : la demande est acceptée
    puis ignorée (le client rafraîchira via 18/19).
    """
    reader = PacketReader(packet.body)
    try:
        item_unit_id = reader.read_u32()
    except T4CProtocolError as exc:
        log.warning("requête 21 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    inventory = _session_inventory(server, session)
    if inventory is None:
        return
    if not inventory.equip(item_unit_id):
        log.info(
            "ÉQUIPER refusé item=%d (introuvable/non équipable) client=%s",
            item_unit_id,
            session.address,
        )
        return
    _persist_inventory(server, session)
    # Le client rafraîchit son équipement depuis un 19 complet.
    await handle_view_equiped(server, session, packet)
    log.info("ÉQUIPER item=%d client=%s", item_unit_id, session.address)


async def handle_unequip_slot(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 22 (client @0x434924) : déséquiper un slot.

    Corps confirmé : u8 equipSlot (valeurs vues : 0,1,2,3,4,6,7,8,9,11,12,14,15).
    """
    reader = PacketReader(packet.body)
    try:
        slot = reader.read_u8()
    except T4CProtocolError as exc:
        log.warning("requête 22 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    inventory = _session_inventory(server, session)
    if inventory is None:
        return
    if not inventory.unequip(slot):
        log.info("DÉSÉQUIPER refusé slot=%d (vide) client=%s", slot, session.address)
        return
    _persist_inventory(server, session)
    await handle_view_equiped(server, session, packet)
    log.info("DÉSÉQUIPER slot=%d client=%s", slot, session.address)


async def handle_use_item(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 23 (client @0x434536) : utiliser un objet.

    Corps confirmé : u16 x, u16 y, u32 itemUnitId (x=y=0 pour un
    double-clic dans le sac).
    """
    reader = PacketReader(packet.body)
    try:
        x = reader.read_u16()
        y = reader.read_u16()
        item_unit_id = reader.read_u32()
    except T4CProtocolError as exc:
        log.warning("requête 23 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    inventory = _session_inventory(server, session)
    if inventory is None:
        return
    item = inventory.find(item_unit_id)
    if item is None:
        log.info("UTILISER OBJET introuvable item=%d client=%s", item_unit_id, session.address)
        return
    # Potion de soin (template 2) : +25 HP, clamp à max HP, consommée.
    if item.template_id == 2:
        consumed = inventory.consume(item_unit_id, 1)
        if consumed:
            character = _find_active_character(server, session)
            if character is not None:
                healed = min(25, character.max_hp - character.hp)
                character.hp += healed
                _persist_character_stats(server, session)
                # Le client met à jour son HUD depuis le statut (43).
                server.send_packet(session.address, _write_status(character))
                log.info(
                    "POTION utilisée item=%d soin=%d HP -> %d/%d client=%s",
                    item_unit_id,
                    healed,
                    character.hp,
                    character.max_hp,
                    session.address,
                )
            _persist_inventory(server, session)
            return
    log.info(
        "UTILISER OBJET sans effet item=%d (%d,%d) client=%s",
        item_unit_id,
        x,
        y,
        session.address,
    )


async def handle_use_spell_unit(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 32 (client @0x455BF0) : attaque/sort sur une unité/position.

    Corps confirmé : u16 spellId, u16 targetX, u16 targetY, u32 targetUnitId.
    RE 2026-10-13 : le handler serveur 0x480240 appelle Character::StartAutoCombat
    -> sur une unité hostile, 32 DÉMARRE LE COMBAT (un round d'attaque).
    spellId == 0 = attaque de mêlée de base ; spellId > 0 = sort connu du perso.
    """
    if session.state is not SessionState.IN_WORLD:
        return
    reader = PacketReader(packet.body)
    try:
        spell_id = reader.read_u16()
        x = reader.read_u16()
        y = reader.read_u16()
        target_unit_id = reader.read_u32()
    except T4CProtocolError as exc:
        log.warning("requête 32 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    # spellId > 0 = sort ; spellId == 0 = attaque de mêlée de base.
    if spell_id == 0:
        # Cible = PNJ hostile en vue -> round d'attaque de mêlée.
        npc = world.find_npc(target_unit_id)
        if npc is not None and npc.hostile and world.npc_in_reach(session, npc):
            character = _find_active_character(server, session)
            if character is not None:
                world.resolve_player_attack_on_npc(server, session, npc, character)
                _persist_character_stats(server, session)
                # Riposte de la créature si elle survit.
                if npc.unit_id in world._npcs:
                    world.npc_counterattack(server, npc, session, character)
                return
        return
    character = _find_active_character(server, session)
    if character is None or spell_id not in character.spells:
        log.info(
            "SORT ignoré (non appris) spell=%d cible=%d client=%s",
            spell_id, target_unit_id, session.address,
        )
        return
    # --- Lancement d'un sort connu (PLAN 3.3) ---
    from .spells import SPELL_MANA_COST, spell_name

    cost = SPELL_MANA_COST
    if character.mana < cost:
        world.send_action_failure(server, session, target_unit_id, 32)
        world.send_server_message(server, session, "Mana insuffisant.")
        return
    character.mana -= cost
    _persist_character_stats(server, session)
    world.send_mana_update(server, session, character.mana)
    world.broadcast_spell_casting(
        server, spell_id, session.unit_id or 0, session.pos_x, session.pos_y,
        target_unit_id, x, y, session.pos_world, caster=session,
    )
    # Dégâts du sort sur un PNJ hostile en vue (formule simplifiée : 1d20 + INT/2).
    import random

    npc = world.find_npc(target_unit_id)
    if npc is not None and npc.hostile and world.npc_in_reach(session, npc):
        damage = random.randint(1, 20) + character.intelligence // 2
        npc.hp = max(0, npc.hp - damage)
        hp_percent = (npc.hp * 100) // npc.max_hp if npc.max_hp else 0
        for viewer in world._sessions_in_view_of(server, npc.x, npc.y, npc.world):
            world.send_unit_info_update(server, viewer, npc.appearance, npc.unit_id, hp_percent)
        world.broadcast_attack(
            server, session.unit_id or 0, session.pos_x, session.pos_y,
            npc.unit_id, npc.x, npc.y, hit=True, attack_type=1, world_id=npc.world,
        )
        if npc.hp <= 0:
            world.kill_npc(server, npc, session, character)
    log.info(
        "SORT lancé spell=%d (%s) mana=%d cible=%d client=%s",
        spell_id, spell_name(spell_id), character.mana, target_unit_id, session.address,
    )


async def handle_use_skill_unit(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 42 (client @0x415C00) : utiliser une compétence sur une unité/position.

    Corps confirmé : u16 skillId, u16 targetX, u16 targetY, u32 targetUnitId.
    Aucune compétence utilisable en dehors d'un contexte PNJ : ignorée.
    """
    reader = PacketReader(packet.body)
    try:
        skill_id = reader.read_u16()
        x = reader.read_u16()
        y = reader.read_u16()
        target_unit_id = reader.read_u32()
    except T4CProtocolError as exc:
        log.warning("requête 42 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    # __SKILL_ATTACK = 12 : compétence d'attaque = round de mêlée (C2S 42).
    if skill_id == 12 and session.state is SessionState.IN_WORLD:
        npc = world.find_npc(target_unit_id)
        if npc is not None and npc.hostile and world.npc_in_reach(session, npc):
            character = _find_active_character(server, session)
            if character is not None:
                world.resolve_player_attack_on_npc(server, session, npc, character)
                _persist_character_stats(server, session)
                if npc.unit_id in world._npcs:
                    world.npc_counterattack(server, npc, session, character)
                return
    log.info(
        "COMPÉTENCE ignorée skill=%d cible=%d (%d,%d) client=%s",
        skill_id,
        target_unit_id,
        x,
        y,
        session.address,
    )


async def handle_item_name_request(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 59 (client @0x433C7B) : résolution du nom d'un objet.

    Corps confirmé : u32 itemId.
    Réponse (handler client @0x49E420) : u32 itemId, u16 nameLen, bytes.
    Aucun objet dans le monde : nom vide pour ne pas bloquer le client.
    """
    reader = PacketReader(packet.body)
    try:
        item_id = reader.read_u32()
    except T4CProtocolError as exc:
        log.warning("requête 59 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    # Trace réelle : le client demande le nom par l'unitId de l'objet
    # (le champ u32 du paquet 18), pas par le template. On cherche donc
    # dans l'inventaire de la session, puis on retombe sur le catalogue.
    name = ""
    inventory = _session_inventory(server, session)
    if inventory is not None:
        item = inventory.find(item_id)
        if item is not None:
            name = item.template.name
    if not name:
        from .items import TEMPLATES

        template = TEMPLATES.get(item_id)
        name = template.name if template else ""
    response = PacketWriter(PacketID.ITEM_NAME_REQUEST)
    response.write_u32(item_id)
    response.write_text(name)
    server.send_packet(session.address, response)
    log.info(
        "NOM OBJET item=%d nom=%r client=%s", item_id, name, session.address
    )


async def handle_local_talk(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 30 (client -> serveur @0x47FC90) : parole locale.

    Corps confirmé (passe V5) : u16 x, u16 y, u32 fieldA, u8 direction,
    u32 colorOrStyle, CString text. Diffusée en S2C 27 aux joueurs en vue
    (et à l'émetteur, comme Unit::Talk côté original).
    """
    if session.state is not SessionState.IN_WORLD:
        return
    reader = PacketReader(packet.body)
    try:
        x = reader.read_u16()
        y = reader.read_u16()
        field_a = reader.read_u32()
        direction = reader.read_u8()
        style = reader.read_u32()
        text = reader.read_text()
    except T4CProtocolError as exc:
        log.warning("requête 30 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    if not text:
        return
    world.broadcast_unit_talk(
        server, session, text, direction=direction, style=style & 0xFF
    )


async def handle_puppet_information_request(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 68 C2S : le client demande l'apparence puppet d'une unité.

    Observé en trace réelle : corps u32 unitId (+ 2 u16 de contexte).
    Le client boucle sur cette requête tant qu'il n'a pas l'apparence d'une
    unité visible. Réponse : le 68 S2C standard (u32 unitId + 8 u16).
    """
    reader = PacketReader(packet.body)
    try:
        unit_id = reader.read_u32()
    except T4CProtocolError as exc:
        log.warning("requête 68 malformée de %s : %s", session.address, exc)
        return
    if unit_id == 0 or unit_id == (session.unit_id or 0):
        # Le client demande son propre puppet : déjà envoyé au 46.
        return
    # Cherche la session correspondante en monde.
    for other in server.sessions.values():
        if (
            other is not session
            and other.unit_id == unit_id
            and other.state is SessionState.IN_WORLD
        ):
            puppet = PacketWriter(PacketID.PUPPET_INFORMATION)
            puppet.write_i32(unit_id)
            # Apparences réelles des items équipés de CE joueur (unitId).
            for appearance in world.puppet_appearances(server, other):
                puppet.write_i16(appearance)
            server.send_packet(session.address, puppet)
            log.debug(
                "PUPPET demandé unité=%d -> envoyé à %s", unit_id, session.address
            )
            return
    # Les PNJ sont aussi des unités visibles : le client demande leur puppet
    # de la même façon. On répond avec leur apparence puppet humanoïde.
    npc = world.find_npc(unit_id)
    if npc is not None:
        puppet = PacketWriter(PacketID.PUPPET_INFORMATION)
        puppet.write_i32(unit_id)
        # Habillage de base pour le PNJ : pantalon + veste.
        for value in (0, 0, 259, 205, 0, 0, 0, 0):
            puppet.write_i16(value)
        server.send_packet(session.address, puppet)
        log.debug(
            "PUPPET PNJ %s (unité=%d) -> %s", npc.name, unit_id, session.address
        )
        return
    log.debug("PUPPET demandé unité=%d introuvable client=%s", unit_id, session.address)


async def handle_unit_talk_request(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 27 C2S : parole locale (format observé en trace réelle).

    Corps : u32 (unitId cible/contexte), u8 direction, u32 style, CString text.
    Le client 1.25 FR envoie ses messages locaux par le 27 — pas le 30.
    Diffusion en S2C 27 aux joueurs en vue + l'émetteur.
    """
    if session.state is not SessionState.IN_WORLD:
        return
    reader = PacketReader(packet.body)
    try:
        context_id = reader.read_u32()
        direction = reader.read_u8()
        style = reader.read_u32()
        text = reader.read_text()
    except T4CProtocolError as exc:
        log.warning("requête 27 malformée de %s : %s", session.address, exc)
        return
    if not text:
        return
    world.broadcast_unit_talk(
        server, session, text, direction=direction, style=style & 0xFF
    )


async def handle_chatter_message(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 49 C2S : message du canal de chatter (RQ_SendChatterMessage @0x4816D0).

    Corps : CString channel, CString message.
    Diffusion S2C 49 (channel, speaker, message) aux membres du canal qui
    écoutent — format d'affichage client : ["CC <canal>"] <locuteur>: <message>.
    """
    if session.state is not SessionState.IN_WORLD:
        return
    reader = PacketReader(packet.body)
    try:
        channel = reader.read_text()
        message = reader.read_text()
    except T4CProtocolError as exc:
        log.warning("requête 49 malformée de %s : %s", session.address, exc)
        return
    if not message:
        return
    world.send_chatter_message(server, session, channel, message)


async def handle_whisper_message(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 29 C2S : chuchotement privé (deux CString : cible, texte).

    Livré à la cible sous forme de bulle S2C 27 (le locuteur est l'émetteur).
    """
    if session.state is not SessionState.IN_WORLD:
        return
    reader = PacketReader(packet.body)
    try:
        target_name = reader.read_text()
        text = reader.read_text()
    except T4CProtocolError as exc:
        log.warning("requête 29 malformée de %s : %s", session.address, exc)
        return
    if not target_name or not text:
        return
    sender = session.active_character or ""
    for other in server.sessions.values():
        if (
            other.state is SessionState.IN_WORLD
            and other.active_character
            and other.active_character.casefold() == target_name.casefold()
        ):
            talk = PacketWriter(PacketID.UNIT_TALK)
            talk.write_i32(session.unit_id or 0)
            talk.write_u8(0)
            talk.write_u32(0)
            talk.write_u8(1)
            talk.write_text(text)
            talk.write_text(sender)
            server.send_packet(other.address, talk)
            world.send_server_message(
                server, session, f"Message envoyé à {other.active_character}."
            )
            log.info("CHUCHOTE %s -> %s : %r", sender, target_name, text[:60])
            return
    # Cible hors ligne : message stocké (OfflineMessages) si persistance active.
    if server.persistence is not None and session.account:
        # La cible peut être un personnage d'un autre compte : on retrouve le compte.
        target_account = None
        for row_account, chars in server.characters._by_account.items():
            for ch in chars:
                if ch.name.casefold() == target_name.casefold():
                    target_account = row_account
                    break
        if target_account is not None:
            server.persistence.save_offline_message(target_account, sender, text)
            world.send_server_message(
                server, session, f"{target_name} est hors ligne : message laissé."
            )
            log.info("CHUCHOTE différé %s -> %s : %r", sender, target_name, text[:60])
            return
    world.send_server_message(
        server, session, f"{target_name} n'est pas en jeu."
    )


async def handle_drop_item(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 12 C2S (client @0x47A9B0) : déposer un objet au sol.

    Corps confirmé : u16 x, u16 y, u32 itemUnitId, u32 quantity.
    Retire l'objet du sac, le fait apparaître au sol (popup 0x2714) et
    renvoie le sac mis à jour.
    """
    if session.state is not SessionState.IN_WORLD:
        return
    reader = PacketReader(packet.body)
    try:
        x = reader.read_u16()
        y = reader.read_u16()
        item_unit_id = reader.read_u32()
        quantity = reader.read_u32()
    except T4CProtocolError as exc:
        log.warning("requête 12 malformée de %s : %s", session.address, exc)
        return
    inventory = _session_inventory(server, session)
    if inventory is None:
        return
    item = inventory.find(item_unit_id)
    if item is None:
        world.send_action_failure(server, session, item_unit_id, 12)
        return
    dropped_qty = min(max(1, quantity), item.quantity)
    if not inventory.consume(item_unit_id, dropped_qty):
        world.send_action_failure(server, session, item_unit_id, 12)
        return
    _persist_inventory(server, session)
    ground_unit = server.next_unit_id
    server.next_unit_id += 1
    # Le drop du client porte les coordonnées du clic ; on retombe sur la
    # position du joueur si elles sont hors de vue.
    if not world._in_view(session.pos_x, session.pos_y, x, y):
        x, y = session.pos_x, session.pos_y
    world.spawn_ground_item(
        server, ground_unit, item.template_id, dropped_qty, x, y,
        session.pos_world,
    )
    # Sac mis à jour pour le joueur.
    await handle_view_backpack(server, session, packet)
    log.info(
        "DÉPOSÉ perso=%r item=%d qté=%d à (%d,%d) unité_sol=%d",
        session.active_character, item.template_id, dropped_qty, x, y,
        ground_unit,
    )


async def handle_pickup_unit(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 11 C2S (client @0x47A640) : ramasser une unité au sol / interagir.

    Corps confirmé : u16 x, u16 y, u32 unitId. Le paquet 11 est directionnel :
    sur un objet au sol -> ramassage ; sur un PNJ marchand -> ouverture du
    shop (S2C 41 BUY_LIST + S2C 56 SELL_LIST, handler original Character::GetUnit
    @0x416D90 qui appelle SendBuyItemListFunc/SendSellItemListFunc).
    """
    if session.state is not SessionState.IN_WORLD:
        return
    reader = PacketReader(packet.body)
    try:
        x = reader.read_u16()
        y = reader.read_u16()
        unit_id = reader.read_u32()
    except T4CProtocolError as exc:
        log.warning("requête 11 malformée de %s : %s", session.address, exc)
        return
    # Interaction avec un PNJ (GET_UNIT) : marchand -> ouverture du shop.
    npc = world.find_npc(unit_id)
    if npc is not None:
        if not world.npc_in_reach(session, npc):
            return
        if npc.shop:
            world.send_buy_list(server, session, npc)
            world.send_sell_list(server, session, npc)
            log.info(
                "SHOP ouvert perso=%r marchand=%s (%d article(s)) client=%s",
                session.active_character, npc.name, len(npc.shop), session.address,
            )
        elif npc.teach:
            world.send_teach_list(server, session, npc)
            log.info(
                "ENSEIGNEMENT liste envoyée perso=%r PNJ=%s client=%s",
                session.active_character, npc.name, session.address,
            )
        return
    ground = world.find_ground_item(unit_id)
    if ground is None:
        # ACTION_FAILURE corrélé : le client sait que c'est le pickup qui a échoué.
        world.send_action_failure(server, session, unit_id, 11)
        log.info("RAMASSER introuvable unité=%d client=%s", unit_id, session.address)
        return
    if not world._in_view(session.pos_x, session.pos_y, ground.x, ground.y):
        world.send_action_failure(server, session, unit_id, 11)
        return
    world.remove_ground_item(server, unit_id)
    inventory = _session_inventory(server, session)
    if inventory is not None:
        inventory.add(ground.template_id, ground.quantity)
        _persist_inventory(server, session)
    await handle_view_backpack(server, session, packet)
    log.info(
        "RAMASSÉ perso=%r item=%d qté=%d unité_sol=%d",
        session.active_character, ground.template_id, ground.quantity, unit_id,
    )


async def handle_npc_name_request(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Clic/interaction PNJ : renvoie S2C 35 (nom) si l'unité est un PNJ connu.

    Le client demande le nom quand il sélectionne une unité ; le corps
    exact varie selon le contexte (parfois u32 unitId). On tente le u32.
    """
    reader = PacketReader(packet.body)
    try:
        unit_id = reader.read_u32()
    except T4CProtocolError:
        return
    npc = world.find_npc(unit_id)
    if npc is not None:
        world.send_npc_name(server, session, npc)
        log.debug("NOM PNJ %s (unité=%d) -> %s", npc.name, unit_id, session.address)


# -----------------------------------------------------------------------------
# Groupes (PLAN 4.2) — RE 2026-10-13 : C2S 78/79/80/81/88.
# -----------------------------------------------------------------------------


async def handle_group_invite(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """C2S 78 : inviter un joueur dans son groupe.

    Corps (scan handler 0x484020) : u32 targetUnitId (+ u32 de contexte ignoré).
    Si la cible est un joueur en monde et en vue : S2C 78 à la cible.
    """
    if session.state is not SessionState.IN_WORLD:
        return
    reader = PacketReader(packet.body)
    try:
        target_unit_id = reader.read_u32()
    except T4CProtocolError as exc:
        log.warning("requête 78 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    target = world._session_by_unit_id(server, target_unit_id)
    if target is None or target is session:
        return
    if not world._in_view(session.pos_x, session.pos_y, target.pos_x, target.pos_y):
        world.send_server_message(server, session, "Cible hors de portée.")
        return
    world.send_group_invite(server, session, target)


async def handle_group_join(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """C2S 79 : accepter l'invitation en attente (aucun payload)."""
    if session.state is not SessionState.IN_WORLD:
        return
    if not world.join_group(server, session):
        world.send_server_message(server, session, "Aucune invitation en attente.")


async def handle_group_leave(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """C2S 80 : quitter son groupe (aucun payload)."""
    if session.state is not SessionState.IN_WORLD:
        return
    world.leave_group(server, session)


async def handle_group_disband(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """C2S 81 : dissoudre son groupe (leader uniquement, aucun payload)."""
    if session.state is not SessionState.IN_WORLD:
        return
    world.handle_disband_request(server, session)


async def handle_group_autosplit(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """C2S 88 : bascule l'auto-split du groupe (u8)."""
    if session.state is not SessionState.IN_WORLD:
        return
    reader = PacketReader(packet.body)
    try:
        enabled = reader.read_u8()
    except T4CProtocolError as exc:
        log.warning("requête 88 malformée de %s : %s", session.address, exc)
        return
    world.toggle_group_autosplit(server, session, bool(enabled))


# -----------------------------------------------------------------------------
# Marchands (PLAN 3.1) — handlers serveur originaux @0x482940 (achat) et
# @0x482C70 (vente). Formats confirmés passe V5.
# -----------------------------------------------------------------------------


def _shop_and_character(
    server: "T4CServerProtocol", session: "ClientSession", npc_unit_id: int
):
    """Valide la requête marchand : PNJ marchand à portée + perso actif.

    Renvoie (npc, character) ou (None, None) ; l'appelant envoie l'échec
    corrélé S2C 70 {npcUnitId, opcode} comme le serveur original.
    """
    npc = world.find_npc(npc_unit_id)
    if npc is None or not npc.shop or not world.npc_in_reach(session, npc):
        return None, None
    character = _find_active_character(server, session)
    if character is None:
        return None, None
    return npc, character


async def handle_buy_items(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 41 C2S (serveur @0x482940) : acheter des articles à un marchand.

    Corps : u16 x, u16 y, u32 npcUnitId, u16 count, puis count × {u16 itemId, u16 qty}.
    Débite l'or du personnage, ajoute au sac, renvoie : sac (18), or (53),
    stock du marchand rafraîchi (41).
    """
    if session.state is not SessionState.IN_WORLD:
        return
    reader = PacketReader(packet.body)
    try:
        reader.read_u16()  # x
        reader.read_u16()  # y
        npc_unit_id = reader.read_u32()
        count = reader.read_u16()
        entries = [(reader.read_u16(), reader.read_u16()) for _ in range(count)]
    except T4CProtocolError as exc:
        log.warning("requête 41 malformée de %s : %s", session.address, exc)
        return
    npc, character = _shop_and_character(server, session, npc_unit_id)
    if npc is None:
        world.send_action_failure(server, session, npc_unit_id, 41)
        return
    from .items import TEMPLATES

    inventory = _session_inventory(server, session)
    if inventory is None:
        return
    total = 0
    achats: list[tuple[int, int]] = []
    for item_id, qty in entries:
        template = TEMPLATES.get(item_id)
        if template is None or qty == 0:
            continue
        dispo = npc.shop.get(item_id, 0)
        if dispo <= 0:
            continue
        qty = min(qty, dispo)
        total += template.price * qty
        achats.append((item_id, qty))
    if not achats:
        world.send_action_failure(server, session, npc_unit_id, 41)
        return
    if character.gold < total:
        world.send_action_failure(server, session, npc_unit_id, 41)
        world.send_server_message(
            server, session, "Vous n'avez pas assez d'or pour cet achat."
        )
        log.info(
            "ACHAT refusé (or insuffisant) perso=%r or=%d total=%d client=%s",
            character.name, character.gold, total, session.address,
        )
        return
    character.gold -= total
    for item_id, qty in achats:
        inventory.add(item_id, qty)
        remaining = npc.shop.get(item_id, 0) - qty
        if remaining > 0:
            npc.shop[item_id] = remaining
        else:
            npc.shop.pop(item_id, None)
    _persist_character_stats(server, session)
    _persist_inventory(server, session)
    # Réponses : sac mis à jour, solde d'or, stock du marchand rafraîchi.
    await handle_view_backpack(server, session, packet)
    world.send_gold_update(server, session, character.gold)
    world.send_buy_list(server, session, npc)
    log.info(
        "ACHAT perso=%r marchand=%s total=%d or restant=%d articles=%s client=%s",
        character.name, npc.name, total, character.gold, achats, session.address,
    )


async def handle_sell_items(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 56 C2S (serveur @0x482C70) : vendre des objets au marchand.

    Corps : u16 x, u16 y, u32 npcUnitId, puis paires {u32 itemUnitId, u32 qty}
    répétées jusqu'à épuisement du paquet (pas de compteur, branche "bulk").
    Crédite l'or du personnage, retire du sac, renvoie : sac (18), or (53),
    liste de vente rafraîchie (56).
    """
    if session.state is not SessionState.IN_WORLD:
        return
    reader = PacketReader(packet.body)
    try:
        reader.read_u16()  # x
        reader.read_u16()  # y
        npc_unit_id = reader.read_u32()
        entries: list[tuple[int, int]] = []
        while reader.remaining >= 8:
            entries.append((reader.read_u32(), reader.read_u32()))
    except T4CProtocolError as exc:
        log.warning("requête 56 malformée de %s : %s", session.address, exc)
        return
    npc, character = _shop_and_character(server, session, npc_unit_id)
    if npc is None:
        world.send_action_failure(server, session, npc_unit_id, 56)
        return
    inventory = _session_inventory(server, session)
    if inventory is None:
        return
    gain = 0
    ventes: list[tuple[int, int]] = []
    for item_unit_id, qty in entries:
        item = inventory.find(item_unit_id)
        if item is None or item.equip_slot != -1 or qty == 0:
            continue
        qty = min(qty, item.quantity)
        if qty <= 0:
            continue
        unit_price = world.sell_price(item.template)
        gain += unit_price * qty
        inventory.consume(item_unit_id, qty)
        npc.shop[item.template_id] = npc.shop.get(item.template_id, 0) + qty
        ventes.append((item_unit_id, qty))
    if not ventes:
        world.send_action_failure(server, session, npc_unit_id, 56)
        return
    character.gold += gain
    _persist_character_stats(server, session)
    _persist_inventory(server, session)
    await handle_view_backpack(server, session, packet)
    world.send_gold_update(server, session, character.gold)
    world.send_sell_list(server, session, npc)
    log.info(
        "VENTE perso=%r marchand=%s gain=%d or total=%d ventes=%s client=%s",
        character.name, npc.name, gain, character.gold, ventes, session.address,
    )


async def handle_return_to_menu(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """C2S 38 : retour au menu (aucun payload).

    Similaire au paquet 20 (EXIT_GAME) : diffusion de la disparition aux
    autres joueurs, persistance, remise à zéro de la session.
    """
    if session.state is not SessionState.IN_WORLD:
        return
    world.broadcast_object_removed(server, session)
    _persist_character_stats(server, session)
    session.active_character = None
    session.state = SessionState.CHARACTER_MENU
    log.info("RETURN_TO_MENU perso=%r client=%s", session.active_character, session.address)


async def handle_attack_range(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """C2S 24 : attaque à distance (StartAutoCombat).

    Similaire au C2S 32 mais pour les attaques à distance.
    Format supposé : u16 x, u16 y, u32 targetUnitId
    """
    if session.state is not SessionState.IN_WORLD:
        return
    reader = PacketReader(packet.body)
    try:
        x = reader.read_u16()
        y = reader.read_u16()
        target_unit_id = reader.read_u32()
    except T4CProtocolError as exc:
        log.warning("requête 24 malformée de %s : %s", session.address, exc)
        return

    character = _find_active_character(server, session)
    if character is None:
        return

    target = world.find_unit(target_unit_id)
    if target is None:
        world.send_action_failure(server, session, target_unit_id, 24)
        return

    # Vérifier la portée
    if not world.npc_in_reach(session, target):
        world.send_server_message(server, session, "Cible hors de portée.")
        return

    # Simuler une attaque à distance (même logique que 32)
    await handle_use_spell_unit(server, session, packet)


# -----------------------------------------------------------------------------
# Étape 37 : opcodes C2S dont le format filaire est confirmé par désassemblage
# de « T4C Server.exe » (dumps dans /tmp/stub_handlers, REPORT_lotB/lotC).
# La sémantique serveur de plusieurs opcodes reste hypothétique : ces handlers
# décodent strictement le corps et loguent les champs, sans envoi S2C tant que
# la sémantique n'est pas confirmée par une trace réelle.
# Rappel calibration : 0x4863F0=read_u32, 0x4864B0=read_u16, 0x486540=read_u8 ;
# 0x486150 est un WRITER (append S2C), pas une lecture wire — les « strings »
# des rapports lotB/lotC pour 54/71/72 sont des appends, pas des lectures.
# -----------------------------------------------------------------------------


async def handle_op28(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 28 C2S (@0x47F680) : deux chaînes préfixées + u32 réservé.

    Corps (désassemblage, big-endian) : u16 len1 + len1×u8 (string1),
    u32 réservé (jamais utilisé côté original), u16 len2 + len2×u8 (string2).
    Hypothèse : famille whisper / talk privé (garde d'erreur interne 0x1C03).
    Sémantique non confirmée : décodage + log uniquement.
    """
    reader = PacketReader(packet.body)
    try:
        string1 = reader.read_bytes(reader.read_u16()).decode(
            "cp1252", errors="replace"
        )
        reserved = reader.read_u32()
        string2 = reader.read_bytes(reader.read_u16()).decode(
            "cp1252", errors="replace"
        )
    except T4CProtocolError as exc:
        log.warning("requête 28 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    log.info(
        "C2S 28 (talk privé ?) de %s : string1=%r réservé=%d string2=%r",
        session.address, string1[:40], reserved, string2[:40],
    )


async def handle_op36(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 36 C2S (@0x480820) : corps fixe de 8 octets.

    Corps : u32 + u16 + u16. Hypothèse : ABORT / CANCEL d'une action en
    cours. Sémantique non confirmée : décodage + log uniquement.
    """
    reader = PacketReader(packet.body)
    try:
        field_a = reader.read_u32()
        field_b = reader.read_u16()
        field_c = reader.read_u16()
    except T4CProtocolError as exc:
        log.warning("requête 36 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    log.info(
        "C2S 36 (abort/cancel ?) de %s : a=%d b=%d c=%d",
        session.address, field_a, field_b, field_c,
    )


async def handle_op54(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 54 C2S (@0x482150) : requête sur une liste d'entités.

    Corps : u16 cléA, u16 cléB, u32 id, u16 count ; si count ≠ 0 :
    u32 × count puis u32 sentinelle (malloc(count*4) côté original).
    La logique serveur (find 0x471EC0, struct 0x4B1DB0) n'est pas
    reproduite : décodage + log uniquement.
    """
    reader = PacketReader(packet.body)
    try:
        key_a = reader.read_u16()
        key_b = reader.read_u16()
        entity_id = reader.read_u32()
        count = reader.read_u16()
        ids: list[int] = []
        sentinel: int | None = None
        if count:
            ids = [reader.read_u32() for _ in range(count)]
            sentinel = reader.read_u32()
    except T4CProtocolError as exc:
        log.warning("requête 54 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    log.info(
        "C2S 54 de %s : cléA=%d cléB=%d id=%d count=%d ids=%s sentinel=%s",
        session.address, key_a, key_b, entity_id, count,
        ids[:8], sentinel,
    )


async def handle_op58(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 58 C2S (@0x482EE0) : six octets de flags multi-catégories.

    Corps : 6× u8 (le 4e est lu puis jeté côté original ; les autres
    pilotent des catégories via 0x438FD0). Sémantique non confirmée :
    décodage + log uniquement.
    """
    reader = PacketReader(packet.body)
    try:
        flags = [reader.read_u8() for _ in range(6)]
    except T4CProtocolError as exc:
        log.warning("requête 58 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    log.info("C2S 58 (flags catégories) de %s : %s", session.address, flags)


async def handle_op71(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 71 C2S (@0x483CA0) : lookup entité + champs de mise à jour.

    Corps filaire : u32 clé, u16, u16 (lectures @0x483CEE/0x483CF9/0x483D04).
    Les deux « strings » du désassemblage (maxLen 70/71) sont des appends S2C
    (writer 0x486150, ecx = buffer local), pas des lectures wire.
    Sémantique non confirmée : décodage + log uniquement.
    """
    reader = PacketReader(packet.body)
    try:
        search_key = reader.read_u32()
        field_b = reader.read_u16()
        field_c = reader.read_u16()
    except T4CProtocolError as exc:
        log.warning("requête 71 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    log.info(
        "C2S 71 (lookup entité) de %s : clé=%d b=%d c=%d",
        session.address, search_key, field_b, field_c,
    )


async def handle_op72(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 72 C2S (@0x483EC0) : u16 mode, gateé par l'état de session.

    Corps filaire : u16 seul (lecture @0x483EFA ; les « strings » du
    désassemblage sont des appends S2C via writer 0x486150). Gate original :
    champ session ≠ 0 → skip silencieux. Sémantique non confirmée :
    décodage + log uniquement.
    """
    reader = PacketReader(packet.body)
    try:
        mode = reader.read_u16()
    except T4CProtocolError as exc:
        log.warning("requête 72 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    log.info("C2S 72 (mode ?) de %s : mode=%d", session.address, mode)


async def handle_op74(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 74 C2S (@0x481B00) : blob binaire à longueur préfixée.

    Corps : u16 N puis N× u8 (copie malloc(N+1) NUL-terminée côté original,
    puis transformation via imports IAT — non requise pour le décodage).
    """
    reader = PacketReader(packet.body)
    try:
        size = reader.read_u16()
        blob = reader.read_bytes(size)
    except T4CProtocolError as exc:
        log.warning("requête 74 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    log.info(
        "C2S 74 (blob) de %s : %d octet(s) %s…",
        session.address, len(blob), blob[:8].hex(),
    )


async def handle_op85(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 85 C2S (@0x484700) : commande double-id sur le sous-objet session.

    Corps : u32 (@0x484735) puis u32 (@0x484740) ; appel original
    0x420A00(session->0x20, a, b, 0). La lecture u32 @0x484843 appartient
    à la fonction adjacente (prologue SEH @0x484810), pas à ce handler.
    Sémantique non confirmée : décodage + log uniquement.
    """
    reader = PacketReader(packet.body)
    try:
        field_a = reader.read_u32()
        field_b = reader.read_u32()
    except T4CProtocolError as exc:
        log.warning("requête 85 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    log.info(
        "C2S 85 (double-id) de %s : a=%d b=%d",
        session.address, field_a, field_b,
    )


async def handle_op86(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 86 C2S (@0x481DC0) : blob + octet de mode (famille 74).

    Corps : u16 N (@0x481DF3), N× u8 (@0x481E20), u8 flag (@0x481E32).
    """
    reader = PacketReader(packet.body)
    try:
        size = reader.read_u16()
        blob = reader.read_bytes(size)
        flag = reader.read_u8()
    except T4CProtocolError as exc:
        log.warning("requête 86 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    log.info(
        "C2S 86 (blob+flag) de %s : %d octet(s) flag=%d",
        session.address, len(blob), flag,
    )


async def handle_op93(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Requête 93 C2S (@0x484DF0) : commande u32 simple (toggle/select par id).

    Corps : u32 unique (@0x484E2A) ; appel original 0x421410(session->0x20, id).
    La lecture u32 @0x484F38 appartient à la fonction adjacente (prologue
    @0x484EF0), pas à ce handler. Sémantique non confirmée : décodage + log.
    """
    reader = PacketReader(packet.body)
    try:
        value = reader.read_u32()
    except T4CProtocolError as exc:
        log.warning("requête 93 malformée de %s : %s", session.address, exc)
        return
    _ensure_consumed(reader, packet.packet_id)
    log.info("C2S 93 (select ?) de %s : valeur=%d", session.address, value)


# -----------------------------------------------------------------------------
# Handlers stub pour les paquets C2S identifiés RE mais non encore décodés.
# Chaque handler loggue la réception et sera enrichi au fur et à mesure des
# captures client / analyses binaires.
# -----------------------------------------------------------------------------

# Étape 37 : 28/36/54/58/71/72/74/85/86/93 ont été décodés (désassemblage).
# Rests à rapporté : 10/16/17 (pas de lecture wire, fonctions complexes),
# 31/33 (0x486150 = writer, aucune lecture wire), 34 (délégation vtable),
# 77 (stub vide dans le binaire original).
UNKNOWN_C2S_OPCODES = (10, 16, 17, 31, 33, 34, 77)


async def handle_unknown_packet(
    server: "T4CServerProtocol", session: "ClientSession", packet: DecodedPacket
) -> None:
    """Handler générique pour les paquets C2S identifiés mais non décodés."""
    log.info(
        "C2S non implémenté opcode=%d body=%d octets client=%s state=%s",
        packet.packet_id,
        len(packet.body),
        session.address,
        session.state.name if session.state else "NONE",
    )

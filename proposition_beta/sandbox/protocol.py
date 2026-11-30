"""Cadrage JSON longueur-prefixee entre le parent et le worker sandbox.

Pourquoi pas ``multiprocessing.Pipe`` : ses methodes ``send``/``recv``
serialisent en pickle. Or le worker execute du code hostile par construction,
et la documentation CPython est explicite : *"Connection.recv() automatically
unpickles the data it receives, which can be a security risk unless you can
trust the process which sent the message."* Une compromission du worker
deviendrait alors une execution de code arbitraire dans le parent, c'est a
dire hors du bac a sable.

JSON n'instancie aucun objet : une trame hostile est au pire malformee.

Format d'une trame : 4 octets de longueur (big endian, non signe) suivis du
document JSON encode en UTF-8.

Ce module n'utilise que la bibliotheque standard : il est importe aussi bien
par le parent que par le worker, qui demarre en mode isole.
"""

from __future__ import annotations

import json
import os
import select
import time
from typing import Any

#: Taille maximale acceptee pour une trame (garde-fou memoire cote parent).
MAX_FRAME_BYTES = 32 * 1024 * 1024

_LENGTH_BYTES = 4


class FrameTimeout(Exception):
    """Aucune trame complete n'est arrivee avant l'echeance."""


class FrameProtocolError(Exception):
    """Trame illisible, trop grande, ou flux corrompu."""


def write_frame(fd: int, payload: dict[str, Any]) -> None:
    """Ecrire une trame JSON sur un descripteur de fichier.

    Args:
        fd: Descripteur ouvert en ecriture.
        payload: Document JSON serialisable.

    Raises:
        FrameProtocolError: Si la trame depasse ``MAX_FRAME_BYTES``.
        BrokenPipeError: Si le pair a ferme le descripteur.
    """
    body = json.dumps(payload).encode("utf-8")
    if len(body) > MAX_FRAME_BYTES:
        raise FrameProtocolError(
            f"Frame of {len(body)} bytes exceeds the "
            f"{MAX_FRAME_BYTES} bytes limit."
        )
    header = len(body).to_bytes(_LENGTH_BYTES, "big")
    _write_all(fd, header + body)


def _write_all(fd: int, data: bytes) -> None:
    """Ecrire la totalite du tampon, en gerant les ecritures partielles."""
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


class FrameReader:
    """Lecteur de trames non bloquant au dela d'une echeance.

    Le lecteur conserve un tampon interne : une trame peut arriver en
    plusieurs morceaux sans que l'appelant ait a s'en soucier.
    """

    def __init__(self, fd: int) -> None:
        """Initialiser le lecteur sur un descripteur ouvert en lecture."""
        self._fd = fd
        self._buffer = bytearray()

    def read_frame(self, deadline: float | None = None) -> dict[str, Any]:
        """Lire la prochaine trame complete.

        Args:
            deadline: Instant limite (``time.monotonic()``). ``None`` bloque
                indefiniment, ce qui est le comportement voulu pendant un
                appel d'outil MCP : le sujet precise que les actions des
                outils ne sont pas soumises au timeout du bac a sable.

        Returns:
            Le document JSON decode.

        Raises:
            FrameTimeout: L'echeance est atteinte avant la trame complete.
            EOFError: Le pair a ferme le flux.
            FrameProtocolError: Flux corrompu ou trame trop grande.
        """
        header = self._read_exactly(_LENGTH_BYTES, deadline)
        size = int.from_bytes(header, "big")
        if size > MAX_FRAME_BYTES:
            raise FrameProtocolError(
                f"Peer announced a frame of {size} bytes, above the "
                f"{MAX_FRAME_BYTES} bytes limit."
            )
        body = self._read_exactly(size, deadline)
        try:
            decoded = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as err:
            raise FrameProtocolError(f"Undecodable frame: {err}") from err
        if not isinstance(decoded, dict):
            raise FrameProtocolError("A frame must be a JSON object.")
        return decoded

    def _read_exactly(self, count: int, deadline: float | None) -> bytes:
        """Lire exactement ``count`` octets, ou lever."""
        while len(self._buffer) < count:
            self._wait_readable(deadline)
            chunk = os.read(self._fd, max(count - len(self._buffer), 4096))
            if not chunk:
                raise EOFError("Peer closed the connection.")
            self._buffer.extend(chunk)
        out = bytes(self._buffer[:count])
        del self._buffer[:count]
        return out

    def _wait_readable(self, deadline: float | None) -> None:
        """Attendre que le descripteur soit lisible avant l'echeance."""
        if deadline is None:
            select.select([self._fd], [], [])
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise FrameTimeout("Deadline reached before a complete frame.")
        ready, _, _ = select.select([self._fd], [], [], remaining)
        if not ready:
            raise FrameTimeout("Deadline reached before a complete frame.")

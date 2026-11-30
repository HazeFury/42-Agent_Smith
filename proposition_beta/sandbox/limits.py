"""Quotas systeme du worker : memoire, reseau, environnement, minuterie.

Tout est obtenu avec la bibliotheque standard, comme l'impose le sujet
(aucun paquet du type RestrictedPython).
"""

from __future__ import annotations

import os
import resource
import signal
import sys
from types import FrameType
from typing import Any, Iterable, NoReturn

#: Variables d'environnement conservees dans le worker. Tout le reste est
#: efface : les cles d'API du parent ne doivent jamais etre lisibles par le
#: code genere par le LLM.
_ENV_KEEP = ("PATH", "LANG", "LC_ALL", "TZ", "HOME", "TMPDIR")


class SandboxTimeout(BaseException):
    """Minuterie d'execution expiree.

    Herite de ``BaseException`` pour qu'un ``except Exception`` ecrit par le
    LLM ne puisse pas neutraliser la coupure.
    """


class ResourceLimits:
    """Applique les verrous systeme dans le processus courant."""

    @staticmethod
    def scrub_environment(keep: Iterable[str] = _ENV_KEEP) -> None:
        """Vider ``os.environ`` sauf les variables strictement utiles."""
        preserved = {
            name: os.environ[name] for name in keep if name in os.environ
        }
        os.environ.clear()
        os.environ.update(preserved)

    @staticmethod
    def apply_memory_limit(max_memory_mb: int) -> None:
        """Plafonner l'espace d'adressage du processus.

        Un depassement leve ``MemoryError`` dans le code sandboxe, ce qui est
        rattrape et rapporte, plutot que de faire saturer la machine hote.
        """
        if max_memory_mb <= 0:
            return
        limit = max_memory_mb * 1024 * 1024
        for resource_id in (resource.RLIMIT_AS, resource.RLIMIT_DATA):
            try:
                soft, hard = resource.getrlimit(resource_id)
                ceiling = limit if hard == resource.RLIM_INFINITY else min(
                    limit, hard
                )
                resource.setrlimit(resource_id, (ceiling, hard))
            except (ValueError, OSError):
                # Certaines plateformes refusent RLIMIT_DATA : RLIMIT_AS
                # suffit a contenir l'allocation.
                continue

    @staticmethod
    def limit_core_dumps() -> None:
        """Interdire les fichiers core (un crash ne doit rien ecrire)."""
        try:
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        except (ValueError, OSError):
            pass

    @staticmethod
    def disable_network() -> None:
        """Neutraliser toute creation de connexion entrante ou sortante.

        Les points d'entree de ``socket`` et du module d'extension
        ``_socket`` sont remplaces par des fonctions qui levent. Un
        reimport renvoie l'objet module deja modifie depuis
        ``sys.modules``.
        """

        def _refuse(*args: Any, **kwargs: Any) -> NoReturn:
            raise PermissionError(
                "Network access is disabled inside the sandbox."
            )

        import socket as _socket_module

        blocked = (
            "socket",
            "socketpair",
            "create_connection",
            "create_server",
            "getaddrinfo",
            "gethostbyname",
            "gethostbyname_ex",
            "getnameinfo",
            "dup",
        )
        for module_name in ("socket", "_socket"):
            module = sys.modules.get(module_name)
            if module is None:
                continue
            for attribute in blocked:
                if hasattr(module, attribute):
                    setattr(module, attribute, _refuse)

        # Garde-fou supplementaire : la classe de base elle-meme.
        if hasattr(_socket_module, "SocketType"):
            setattr(_socket_module, "SocketType", _refuse)

    @staticmethod
    def install_timeout_handler() -> None:
        """Installer le gestionnaire ``SIGALRM`` de la minuterie."""

        def _on_alarm(signum: int, frame: FrameType | None) -> NoReturn:
            raise SandboxTimeout("Execution time limit reached.")

        signal.signal(signal.SIGALRM, _on_alarm)

    @staticmethod
    def start_timer(seconds: float) -> None:
        """Armer la minuterie d'execution."""
        if seconds > 0:
            signal.setitimer(signal.ITIMER_REAL, seconds)

    @staticmethod
    def stop_timer() -> float:
        """Desarmer la minuterie et retourner le temps restant."""
        remaining, _ = signal.setitimer(signal.ITIMER_REAL, 0)
        return float(remaining)

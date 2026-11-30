"""Arrêt propre sur ``SIGTERM`` / ``SIGINT``, en deux phases.

La moulinette applique un délai dur : au dépassement, elle envoie
``SIGTERM`` au groupe de processus de l'agent, attend **10 secondes**, puis
``SIGKILL`` (``moulinette/moulinette/__main__.py``, ``run_agent``). Par
défaut, Python n'intercepte pas ``SIGTERM`` : le processus meurt sur place,
sans exécuter les blocs ``finally``, sans fermer les gestionnaires de
contexte, sans ``atexit``.

Ce que l'on perd alors n'est pas la tâche courante — elle est déjà comptée
comme échouée — mais **les ressources qui survivent au processus** :

- un conteneur Docker appartient au démon, pas au groupe de processus. Rien
  ne lui signale la mort de l'agent, et il continue de consommer CPU,
  mémoire et disque. Sur une série de tâches, des conteneurs orphelins
  peuvent faire échouer les suivantes. Le sujet demande explicitement que
  leur nettoyage puisse encore s'exécuter dans ce cas ;
- le worker du bac à sable, lui, se régule seul : son stdin reçoit EOF à la
  mort du parent et il sort de lui-même. Il n'a besoin de rien ici.

**Deux phases, parce que le processus a deux régimes.**

Phase 1, synchrone — analyse des arguments, démarrage du conteneur,
connexion MCP : :func:`install_signal_handlers` convertit le signal en
:class:`ShutdownRequested`, qui dérive de ``SystemExit``. L'exception se
propage par le chemin normal, donc le nettoyage déjà écrit s'exécute là où
il est, et non dans le gestionnaire — où faire des entrées-sorties serait
hasardeux, un gestionnaire s'exécutant à un point arbitraire du programme.

Phase 2, asynchrone — pendant que la boucle d'évènements tourne : lever une
exception depuis un gestionnaire classique interromprait ``asyncio.run``
brutalement et laisserait des tâches en suspens.
:func:`async_shutdown_guard` passe par ``loop.add_signal_handler``, qui
annule la tâche courante ; l'annulation déroule les ``finally`` des
coroutines, puis le garde la retraduit en :class:`ShutdownRequested`.

Ce module n'a aucun effet de bord à l'import : installer un gestionnaire est
une décision du processus hôte, jamais d'une bibliothèque importée. Seuls
les points d'entrée (``agent_mbpp.py``, ``agent_swebench.py``) appellent la
phase 1, et seule la coroutine d'entrée de l'agent ouvre la phase 2.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
from types import FrameType
from typing import AsyncIterator, List, Optional, Tuple

#: Signaux traités : celui de la moulinette, et celui du clavier.
SHUTDOWN_SIGNALS: Tuple[signal.Signals, ...] = (
    signal.SIGTERM,
    signal.SIGINT,
)

#: Convention POSIX pour un processus terminé par un signal.
EXIT_CODE_BASE = 128


def exit_code_for(signum: int) -> int:
    """Donner le code de sortie conventionnel pour un signal.

    ``SIGTERM`` donne 143 et ``SIGINT`` 130, comme le ferait un shell.

    Args:
        signum: Numéro du signal reçu.

    Returns:
        Le code de sortie à transmettre au processus appelant.
    """
    return EXIT_CODE_BASE + signum


class ShutdownRequested(SystemExit):
    """Demande d'arrêt reçue par signal.

    Dérive de ``SystemExit``, donc de ``BaseException`` : un ``except
    Exception`` ne l'attrape pas par accident, mais les blocs ``finally`` et
    les ``__exit__`` des gestionnaires de contexte s'exécutent normalement.
    C'est exactement ce que l'on veut — le nettoyage reste là où les
    ressources sont possédées.
    """

    def __init__(self, signum: int) -> None:
        """Mémoriser le signal et fixer le code de sortie.

        Args:
            signum: Numéro du signal reçu.
        """
        super().__init__(exit_code_for(signum))
        self.signum = signum

    def __str__(self) -> str:
        """Nommer le signal plutôt que son numéro."""
        return f"{signal.Signals(self.signum).name} received"


def install_signal_handlers(
    signals: Tuple[signal.Signals, ...] = SHUTDOWN_SIGNALS,
) -> None:
    """Installer la phase 1 : convertir les signaux en ``SystemExit``.

    À appeler le plus tôt possible dans ``main()``, **avant** de créer le bac
    à sable ou de démarrer le conteneur : sinon il existe une fenêtre pendant
    laquelle des ressources existent sans que rien ne les libère.

    Args:
        signals: Signaux à intercepter.

    Raises:
        ValueError: L'appel n'a pas lieu dans le thread principal. ``signal``
            ne le permet pas, et c'est une erreur de conception plutôt qu'un
            cas à rattraper : seul le processus hôte installe des
            gestionnaires.
    """
    for signum in signals:
        signal.signal(signum, _raise_shutdown)


def _raise_shutdown(signum: int, frame: Optional[FrameType]) -> None:
    """Lever :class:`ShutdownRequested` depuis le gestionnaire de signal.

    Le corps est volontairement réduit à une levée d'exception. Un
    gestionnaire s'exécute entre deux instructions, à un endroit
    imprévisible : y écrire un fichier risquerait de tomber au milieu d'une
    écriture en cours ailleurs.

    Args:
        signum: Numéro du signal reçu.
        frame: Pile d'exécution au moment du signal, inutilisée.

    Raises:
        ShutdownRequested: Toujours.
    """
    raise ShutdownRequested(signum)


class _AsyncShutdownState:
    """Ce que la phase 2 retient du signal reçu."""

    def __init__(self) -> None:
        """Démarrer sans signal reçu."""
        self.signum: Optional[int] = None

    @property
    def requested(self) -> bool:
        """Dire si un arrêt a été demandé."""
        return self.signum is not None


@contextlib.asynccontextmanager
async def async_shutdown_guard(
    signals: Tuple[signal.Signals, ...] = SHUTDOWN_SIGNALS,
) -> AsyncIterator[_AsyncShutdownState]:
    """Ouvrir la phase 2 : annuler la tâche courante sur signal.

    À utiliser dans la coroutine d'entrée de l'agent, une fois la boucle
    d'évènements en marche :

    .. code-block:: python

        async with async_shutdown_guard():
            await loop.run(task_id, benchmark, prompt, started_at=T0)

    L'annulation est coopérative : elle est délivrée au prochain point
    d'attente et déroule les ``finally`` des coroutines traversées. Si un
    signal est bien à l'origine de l'annulation, le garde la retraduit en
    :class:`ShutdownRequested` pour que l'appelant distingue un arrêt demandé
    d'une annulation ordinaire.

    À la sortie, la phase 1 est réinstallée : ``remove_signal_handler``
    rétablit ``SIG_DFL``, pas le gestionnaire précédent. Sans cette
    précaution, le nettoyage qui suit la boucle se retrouverait sans
    protection.

    Args:
        signals: Signaux à intercepter.

    Yields:
        L'état de la demande d'arrêt, consultable pendant le bloc.

    Raises:
        ShutdownRequested: Un signal a provoqué l'annulation.
        asyncio.CancelledError: L'annulation vient d'ailleurs ; elle est
            propagée telle quelle.
    """
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    state = _AsyncShutdownState()
    installed: List[signal.Signals] = []

    for signum in signals:
        try:
            loop.add_signal_handler(
                signum, _request_async_shutdown, signum, state, task
            )
        except (NotImplementedError, RuntimeError):
            # Plateforme sans gestion asyncio des signaux : la phase 1
            # reste en place et fait office de repli.
            continue
        installed.append(signum)

    try:
        yield state
    except asyncio.CancelledError:
        if state.signum is not None:
            raise ShutdownRequested(state.signum) from None
        raise
    finally:
        for signum in installed:
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.remove_signal_handler(signum)
        install_signal_handlers(tuple(installed))


def _request_async_shutdown(
    signum: int,
    state: _AsyncShutdownState,
    task: Optional["asyncio.Task[object]"],
) -> None:
    """Noter le signal et annuler la tâche surveillée.

    Un second signal ne relance pas l'annulation : la première demande
    gagne, et insister ne ferait qu'empiler des annulations sur une tâche
    déjà en train de se dérouler.

    Args:
        signum: Numéro du signal reçu.
        state: État partagé avec le garde.
        task: Tâche à annuler, si la boucle en exécutait une.
    """
    if state.signum is not None:
        return
    state.signum = signum
    if task is not None and not task.done():
        task.cancel()

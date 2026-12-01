"""Arrêt propre sur ``SIGTERM`` / ``SIGINT``.

La moulinette applique un délai dur : au dépassement, elle envoie
``SIGTERM`` au groupe de processus de l'agent, attend **10 secondes**, puis
``SIGKILL`` (``moulinette/moulinette/__main__.py``, ``run_agent``). Par
défaut, Python n'intercepte pas ``SIGTERM`` : le processus meurt sur place,
sans exécuter les blocs ``finally``, sans fermer les gestionnaires de
contexte, sans ``atexit``.

Ce que l'on perd alors n'est pas la tâche courante — elle est déjà comptée
comme échouée — mais **les ressources qui survivent au processus** : un
conteneur Docker appartient au démon, pas au groupe de processus. Rien ne
lui signale la mort de l'agent, et il continue de consommer CPU, mémoire et
disque. Sur une série de tâches, des conteneurs orphelins peuvent faire
échouer les suivantes. Le sujet demande explicitement que leur nettoyage
puisse encore s'exécuter dans ce cas.

:func:`install_signal_handlers` convertit le signal en
:class:`ShutdownRequested`, qui dérive de ``SystemExit``. L'exception se
propage par le chemin normal, donc le nettoyage déjà écrit s'exécute là où
il est, et non dans le gestionnaire — où faire des entrées-sorties serait
hasardeux, un gestionnaire s'exécutant à un point arbitraire du programme.

Ce module n'a aucun effet de bord à l'import : installer un gestionnaire est
une décision du processus hôte, jamais d'une bibliothèque importée. Seuls
les points d'entrée (``agent_mbpp.py``, ``agent_swebench.py``) le font.
"""

from __future__ import annotations

import signal
from types import FrameType
from typing import Optional, Tuple

#: Signaux traités : celui de la moulinette, et celui du clavier.
SHUTDOWN_SIGNALS: Tuple[signal.Signals, ...] = (
    signal.SIGTERM,
    signal.SIGINT,
)

#: Convention POSIX pour un processus terminé par un signal.
EXIT_CODE_BASE = 128


def exit_code_for(signum: int) -> int:
    """Donner le code de sortie conventionnel pour un signal.

    ``SIGTERM`` donne 143 (128 + 15) et ``SIGINT`` 130 (128 + 2),
      comme le ferait un shell.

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
    """Convertir les signaux d'arrêt en ``SystemExit``.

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

    Les signaux suivants sont d'abord ignorés, pour qu'un second signal
    n'interrompe pas le nettoyage ; seul ``SIGKILL`` peut alors forcer
    l'arrêt. Rien d'autre n'est fait ici : un gestionnaire s'exécute entre
    deux instructions, à un endroit imprévisible, et y écrire un fichier
    risquerait de tomber au milieu d'une écriture en cours ailleurs. Le
    nettoyage appartient aux blocs ``finally``.

    Args:
        signum: Numéro du signal reçu.
        frame: Pile d'exécution au moment du signal, inutilisée.

    Raises:
        ShutdownRequested: Toujours.
    """
    for handled in SHUTDOWN_SIGNALS:
        signal.signal(handled, signal.SIG_IGN)
    raise ShutdownRequested(signum)

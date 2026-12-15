# Architecture SWE-bench : qui appartient à qui

Choix retenu (sujet V.4, option **b**) : la sandbox tourne **sur l'hôte**, et
les outils du serveur MCP font le pont vers le conteneur Docker avec
`docker exec`.

## Pourquoi l'option (a) a été écartée

Le sujet (section V.4) accepte deux approches, à condition que les contraintes
de sécurité de la sandbox soient appliquées dans les deux cas :

- **(a)** la sandbox est déployée *dans* le conteneur Docker ;
- **(b)** la sandbox tourne sur l'hôte, avec des outils MCP qui font le pont
  vers Docker. **C'est le choix retenu.**

| | (a) sandbox dans le conteneur | (b) sandbox sur l'hôte |
|---|---|---|
| Qui touche au repo | le code du LLM, directement | seulement les outils MCP |
| Sécurité de l'hôte | meilleure : un mur de plus autour de la machine | repose sur les restrictions de la sandbox |
| Contenu des images | il faut y installer Python, la sandbox et `fastmcp` | rien à installer |
| Code déjà écrit | peu réutilisable tel quel | sandbox, client MCP et `DockerManager` existent |
| Communication | un canal à créer entre l'agent (hôte) et la sandbox (conteneur) | le client MCP existant suffit |

Raisons de l'écarter :

1. **Installation dans chaque image.** Chaque tâche a sa propre image. Il
   faudrait y installer notre code et ses dépendances, sans garantie que la
   version de Python de l'image le permette (risque non vérifié, à tester
   image par image).
2. **Un canal de plus à construire.** La boucle de l'agent reste sur l'hôte,
   car elle a besoin des clés API et d'Internet. Il faudrait donc relier
   l'agent à une sandbox qui se trouve de l'autre côté de la paroi du
   conteneur.
3. **Réutilisation du travail existant.** L'agent MBPP fonctionne déjà avec
   une sandbox sur l'hôte et un serveur MCP. L'option (b) prolonge cette
   architecture : seuls le serveur MCP SWE-bench et le câblage Docker restent
   à écrire.

Ce que l'on perd avec (b) : le mur de sécurité supplémentaire du conteneur
autour du code du LLM. Ici, ce code s'exécute sur l'hôte et n'est retenu que
par la sandbox (imports autorisés, pas de réseau, dossiers limités, mémoire
limitée), que le sujet impose de toute façon dans les deux cas.

## Schéma

Les flèches numérotées suivent le trajet d'un appel d'outil.

```
                         ┌──────────────────────────┐
                         │ API DU LLM (Internet)    │
                         └─────────────▲────────────┘
                                       │ ① prompt  ⇄  code Python
 ══ ZONE 1 : TON PROGRAMME  (tout ce bloc meurt si la moulinette le tue) ══════
                                       │
   PROGRAMME PRINCIPAL                 │
   ┌────────────────────┐              │
   │ Boucle de l'agent  │◄─────────────┘
   └─────────┬──────────┘                  ┌──────────────────────┐
             │ ② code à exécuter           │ DockerManager        │
             ▼                             │ (la télécommande)    │
   ┌────────────────────┐                  │ • début : run        │
   │ SANDBOX (worker)   │                  │ • fin   : rm         │
   │ code du LLM,       │                  └──────────┬───────────┘
   │ restreint          │                             │
   └─────────┬──────────┘                             │
             │ ③ read_file(...), run_command(...)     │
             │    via le client MCP                   │
             ▼                                        │
   ┌────────────────────┐                             │
   │ SERVEUR MCP        │  (processus séparé)         │
   │ les outils         │                             │
   └─────────┬──────────┘                             │
             │ ④ docker exec                          │ docker run / rm
             ▼                                        ▼
 ══ ZONE 2 : CLIENT DOCKER = le programme `docker`  → il TRANSMET seulement ══
                                       │
                                       │ ⑤ l'ordre est envoyé au démon
                                       ▼
 ══ ZONE 3 : DÉMON DOCKER (service système)  → il EXÉCUTE ; survit à ton programme
                                       │
                                       ▼
                         ┌──────────────────────────┐
                         │ CONTENEUR  (affecté)     │
                         │ repo + environnement     │
                         │ run  → créé              │
                         │ exec → travaille dedans  │
                         │ rm   → supprimé          │
                         └──────────────────────────┘

 Le résultat remonte par le même chemin : conteneur → démon → client Docker
 → serveur MCP → sandbox → boucle de l'agent → LLM.
```

## Qui possède quoi

| Élément | Zone | Appartient à | Arrêté par |
|---|---|---|---|
| Boucle, `DockerManager`, client MCP | 1 | programme principal | lui-même |
| Sandbox (worker) et serveur MCP | 1 | programme principal (processus enfants) | lui, ou `killpg` |
| Client Docker | 2 | le système (un simple programme) | s'arrête seul après chaque commande |
| Démon Docker | 3 | le système | indépendant du programme |
| **Conteneur** | 3 | **le démon** | **uniquement `docker rm`** |

## Les trois idées à retenir

1. **Le serveur MCP est la seule porte** entre le code du LLM et le conteneur.
2. **Le client Docker transmet, le démon exécute, le conteneur subit** : les
   ordres `run`, `exec` et `rm` *visent* le conteneur.
3. **Le conteneur est hors de la zone 1** : si le programme est tué, il
   survit. C'est pourquoi `DockerManager.stop()` doit s'exécuter dans un
   `finally` avant la fin (le sujet exige ce nettoyage, section V.4 et VI.1).

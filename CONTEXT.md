# Roci core

The words this repo uses for the orchestrator core and the places it runs.

## Where the core runs

**Home**:
A folder that holds the core as `core/` next to one owner's own config, packs and wrappers.
_Avoid_: Install, deployment, workspace

**Instance**:
One running core and runner started from a home's config.
_Avoid_: Server, environment

**Canary home**:
A home whose `core/` is a live clone of this repo and runs `main` as it is.

**Pinned home**:
A home whose `core/` is a copy that changes only when its owner pulls a new one.

**Live instance**:
An instance an owner relies on: it sends real messages and spends real agent quota.
_Avoid_: Production, prod, the real roci

**Rehearsal instance**:
An instance started from a throwaway home with a fake agent backend, which sends nothing outside the machine and spends no quota.
_Avoid_: Test instance, staging, sandbox

# Deployment script notes

`deploy.sh [test|prod]` selects the Compose override, starts the environment, then runs management commands when `RUN_MANAGEMENT_COMMANDS=1`.

Management order: apply Django migrations, preview workflow synchronization with `sync_workflows --check`, apply `sync_workflows`, then collect static files for production. The workflow preview reports how many open DATs need restart; apply publishes the current graph and starts fresh workflow instances for open DATs that lack an active graph pin. Existing section content remains; prior approvals are not carried forward. Closed DATs remain archived.

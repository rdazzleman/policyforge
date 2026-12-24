"""pfq: the machine's queue for heavy work (issue 734; it replaces `heavy`).

    pfq run --owner eng2 --label 734-arm --class cpu --cores 4 -- <command>
    pfq run --owner eng2 --label nightly --detach --limit 100m -- <command>
    pfq status [--one-line]
    pfq withdraw <owner> <label>
    pfq log [--since 2h]
    pfq daemon [--stop]

The invariant: every heavy process a session starts is owned, queued, bounded
and visible. Nothing started through the queue outlives its job, and nothing the
queue did not admit counts as running work: the sweep reports it.

Where each part lives:

    policy   who runs next: pure functions over rows, with the clock passed in
    store    the sqlite file every client and the daemon read and write
    group    a job's process group: a Windows job object, a POSIX session
    machine  load, free memory, the python count and the stray sweep
    client   `run`, `status`, `withdraw`, `log`
    daemon   the housekeeping and the once-a-minute sample

A client can admit its own job: admission is one transaction over the store, so
the queue goes on working with the daemon dead, and a restarted daemon has nothing
to rebuild. What the daemon adds is noticing a client that died and sampling the
machine.

Installed as one file with `python scripts/pfq/install.py`, a zipapp, to
`C:\\policyforge-local\\bin\\pfq`.
"""

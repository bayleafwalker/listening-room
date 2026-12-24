# LR-T06 · Share a visual clock and resume offline

Use one **trusted local operator** and private SQLite database per room
and immutable painting. The operator chooses the UTC origin and selects a
branch on each sync. Give each listener only a complete pack and a copy
of its visual checkpoint through a trusted channel. They can render and
seek privately while disconnected. No service, audio command, location,
external weather lookup or player default changes are involved.

## Exercise a correction

From the checkout in the Nix development shell, run the following in Bash.

```sh
set -eo pipefail
umask 077
work=$(mktemp -d)
pack=src/pixel_scenes/talvisatama
db="$work/authority.sqlite"
grant="$work/editor.grant"
a="$work/a.json"
b="$work/b.json"
room() { python3 scripts/pixel-scene.py room "$@"; }

room init "$db" "$pack" --origin-ms 1798000000000
room grant "$db" "$pack" crossing "$grant" --ttl-ms 600000
room sync "$db" "$pack" crossing "$a"
echo '{"op":"sample","axis":"weather","at_ms":0,"until_ms":960000,"value":0.2}' > "$work/sky.json"
room append "$db" "$pack" crossing "$grant" "$work/sky.json" --expected 0 --key sky
room sync "$db" "$pack" crossing "$b"
room sample "$b" "$pack" --utc-ms 1798000138000 --png "$work/before.png"

echo '{"op":"sample","axis":"weather","at_ms":0,"until_ms":960000,"value":0.9}' > "$work/update.json"
room append "$db" "$pack" crossing "$grant" "$work/update.json" --expected 1 --key fix --replace 1
room revoke "$db" "$pack" crossing "$grant"
room sync "$db" "$pack" crossing "$a"
room sync "$db" "$pack" crossing "$b"
room sample "$a" "$pack" --utc-ms 1798000138000 --png "$work/first.png"
room sample "$b" "$pack" --utc-ms 1798000138000 --png "$work/second.png"
cmp "$work/first.png" "$work/second.png"
```

The room command also runs directly as `python3 src/scene_room_cli.py`.
Use a fresh destination for every grant and PNG. Keep the database,
including any journals, and grant files outside packs and client folders.
Use one cache path per room, branch and listener. Sample outputs include
the branch, pack digest, revision, effective elapsed time, tick, complete
timeline state and SHA-256 of native RGBA bytes.

## Time and order

Room milliseconds are UTC Unix milliseconds minus the nonnegative origin.
Times before the origin are invalid. No automatic calendar, local solar or
hemisphere mapping is defined. The author supplies normalised values.
The same UTC instant, pack, branch and revision give the same result.
Clients must align clocks independently.

| Change example | Meaning |
|---|---|
| `{"op":"sample","axis":"season","at_ms":500,"until_ms":2000,"value":0.1,"end_value":0.8}` | Recorded observation, linearly interpolated from the start to exclusive expiry. Omit end_value to hold. |
| `{"op":"override","axis":"daylight","at_ms":0,"until_ms":12000,"value":0}` | Manual override wins over observations. For either kind, latest active start wins, then highest original sequence. Expiry reveals an older active value or authored default. |
| `{"op":"rate","at_ms":1000,"milli":1250}` | Play at 1.25× from room millisecond 1000. Use 0 to pause and 1000 to resume normally. Rates through 4000 require nondecreasing start times. Integer microsecond anchors integrate each segment without moving earlier frames. |
| `{"op":"event","id":"pass","at_ms":130000}` | Retime an existing branch event within the repeating episode. This is a new revision of the entire schedule. Last effective sequence for the event wins. Native validation still applies to curve endpoints. |

Rate and environment intervals use room time, even while paused. The
integrated elapsed milliseconds feed both local ticks and episode ages,
with each wrapping at its own native period. Event times use episode
milliseconds. Changes affect only the targeted branch. There is no
mutable live forecast in a query. To replay a superseded revision offline,
keep its checkpoint separately before refreshing.

Each branch starts at revision zero. Every successful append allocates
one sequence under a SQLite write transaction with an expected revision
and branch-scoped idempotency key (lowercase slug, up to 64 characters).
An identical retry returns the original sequence after authorisation.
Conflicting reuse or stale expectations fail. A correction targets the
original sequence, even for a repeated correction. It replaces that
operation in the effective prefix and preserves the append log. No history
is rewritten in place. The operator checkpoints every eight revisions,
invalidates checkpoints at and beyond a corrected sequence on that branch,
and leaves siblings alone. Sync validates a client's prefix against the
authoritative result digest and replays only the suffix after the newer of
that prefix and the latest valid server checkpoint. It then compiles the
effective visual changes. Bound each branch to 4,096 commits including
corrections. Start a new room for a different pack or a longer run.

## Authority and failure recovery

The operator account owns the local database, trusted system clock, grant
issuance and revocation. A grant is a private bearer file for a single
branch and database for up to 24 hours. Every append, including a retry
or correction, checks the live grant independently of the visual clock.
Writes recheck expiry before commit. Revocation deletes the grant record.
Do not give a listener filesystem access to the operator workspace or
run untrusted callers as the operator. File checksums detect accidental
drift. They cannot establish who supplied an offline file. This local
boundary does not implement a remote authentication service.

Only the visual checkpoint crosses the boundary. It binds the room,
pack digest (scene, indexed plate, world, optional registered artwork),
seed, branch, UTC origin, last applied sequence, effective changes and
phase anchors. Restoring it cannot restore a grant. Do not recover the
grant store by rolling the whole database back. For authority recovery
create a fresh room, review and reapply accepted changes, and issue fresh
grants explicitly.

Sync serialises cache writers and atomically renames a complete, flushed
snapshot. On interruption, retry with the previous complete cache. A
missing or mismatched pack, corrupt checkpoint or divergent history
raises an error. Keep rendering the last loaded client and matching pack,
or display the still until a complete matching pair is available. If a
cache is corrupt, preserve it for inspection and sync to a fresh path.
Use local filesystems with SQLite locking and directory flock support.
Rollback to ordinary local history by sampling the original pack without
the room command. No catalogue or audio migration is needed.

## Reproduce the evidence

```sh
set -o pipefail
python3 experiments/lr_t06/replay.py | cmp - experiments/lr_t06/evidence.json
python3 tests/run_suites.py tests/test_listening_scene_room.py
```

[Recorded evidence](../../experiments/lr_t06/evidence.json) covers both
bundled paintings. Independent authority handles and checkpoint files
agree at late join and at four out-of-order instants after correction.
An interrupted rename retains revision two. A revoked write after restore
cannot advance revision three. The tests also exercise concurrent writers,
expiry at commit, conditional retry, branch-local checkpoint invalidation,
event retiming, clock anchoring, environment precedence and stale packs.

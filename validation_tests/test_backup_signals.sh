#!/usr/bin/env bash
# ops/backup.sh when a run ends early: by a signal, by its own time limits, by a
# failed check, or by SIGKILL.
#
#   bash validation_tests/test_backup_signals.sh [CASE...]   # e.g. term_group
#
# Stand-ins for docker and for df, mkdir, test, mountpoint, gzip and cp
# (fixtures/backup_stubs) go on PATH, so this needs no Docker and never skips;
# only the copy case needs /dev/shm. The invariants are that status.json says ok
# only when the run's dump is in place, that a run ended early leaves no .part,
# no pg_dump error file and no process behind, and that a stuck daemon, dump or
# share ends the run with a reason. Before these fixes a SIGTERM mid-dump
# recorded status ok, detail "completed", 0 bytes, and left the .part.
set -uo pipefail  # no errexit: keeps going after a failed assertion, to report them all
cd "$(dirname "$0")/.." || exit 1
# Overridable so a planted fault in a scratch copy can be run against these tests.
readonly SCRIPT=${BACKUP_SCRIPT:-ops/backup.sh}
readonly STUBS=validation_tests/fixtures/backup_stubs
readonly PROBED=(df mkdir test mountpoint gzip cp mv)
SQL_END="application_name = 'sentinel-backup' AND datname = current_database()"
SQL_END+=" AND pid <> pg_backend_pid()"
readonly SQL_END
fails=0
RUN_ARGS=()

ok()   { printf '  ok    %s\n' "$1"; }
bad()  { printf '  FAIL  %s  (%s)\n' "$1" "$2"; fails=$((fails + 1)); }
want() { if [[ $2 == "$3" ]]; then ok "$1"; else bad "$1" "got '$2', wanted '$3'"; fi; }
says() { if grep -qF -- "$3" <<<"$2"; then ok "$1"; else bad "$1" "${2:0:300}"; fi; }
within() { if (($2 >= $3 && $2 < $4)); then ok "$1 (${2}s)"; else bad "$1" "${2}s"; fi; }
field() {
    python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get(sys.argv[2], ""))' \
        "$1" "$2" 2>/dev/null
}
yes_no() { if [[ -e $1 ]]; then echo yes; else echo no; fi; }
parts() { find "$1" -maxdepth 1 -name 'sentinel-*.part' | wc -l; }
dumps() { find "$1" -maxdepth 1 -name 'sentinel-*.sql.gz' | wc -l; }
# leftovers DIR: processes still carrying the run's marker in their environment,
# which every process the run started inherits.
leftovers() { grep -lsxzF -- "BACKUP_TEST_MARK=$1" /proc/[0-9]*/environ | wc -l; }

# backup_env DIR [ENV...]: the environment of one run into DIR, with the stubs
# first on PATH. Each case gets its own stub log, PID file and marker.
backup_env() {
    local d=$1
    shift
    mkdir -p "$d"
    printf '%s\n' env "PATH=$BIN:$PATH" "REAL_PATH=$PATH" "BACKUP_TEST_MARK=$d" \
        "STUB_LOG=$d/stub.log" "STUB_PIDFILE=$d/stub.pids" "STUB_MARK=$d/stub.mark" \
        SENTINEL_PG_CONTAINER=stub-pg "SENTINEL_BACKUP_DIR=$d" \
        SENTINEL_BACKUP_REQUIRE_MOUNT=0 SENTINEL_BACKUP_MIN_FREE_MB=1 "$@"
}

# run_backup DIR [ENV...]: one run in the foreground, under a limit. Prints its
# output and sets RC and TOOK. RUN_ARGS holds the script's own arguments.
run_backup() {
    local d=$1 t0
    shift
    local cmd=()
    mapfile -t cmd < <(backup_env "$d" "$@")
    t0=$(date +%s)
    timeout -k 5 150 "${cmd[@]}" bash "$SCRIPT" "${RUN_ARGS[@]}" 2>&1
    RC=$?
    TOOK=$(($(date +%s) - t0))
}

# run_bg DIR [ENV...]: run_backup in the background, leaving RC and TOOK in
# DIR/rc and DIR/took, so slow cases can run side by side.
run_bg() {
    local d=$1
    (run_backup "$@" > "$d.log"; echo "$RC" > "$d.rc"; echo "$TOOK" > "$d.took") &
}

# start_backup DIR [ENV...]: one run in the background in its own process group,
# with SIGINT at its default as under cron, returned once the stub dump runs.
start_backup() {
    local d=$1
    shift
    local cmd=()
    mapfile -t cmd < <(backup_env "$d" "$@")
    env --default-signal=INT setsid "${cmd[@]}" bash "$SCRIPT" > "$d/run.log" 2>&1 &
    PID=$!
    await "$d/${AWAIT:-stub.pids}"
}

# await FILE: wait up to 10 s for FILE to hold something, or to exist when it
# is a stub's .mark.
await() {
    for _ in {1..100}; do
        if [[ -s $1 || ($1 == *.mark && -e $1) ]]; then return 0; fi
        sleep 0.1
    done
    bad "$1 appeared" "not after 10 s"
}

# signal_run SIGNAL TARGET: send SIGNAL to the run's shell (pid) or its whole
# process group (group), wait for it, and set RC and TOOK.
signal_run() {
    local t0
    t0=$(date +%s)
    if [[ $2 == group ]]; then kill "-$1" -- "-$PID"; else kill "-$1" "$PID"; fi
    RC=0
    wait "$PID" || RC=$?
    TOOK=$(($(date +%s) - t0))
    sleep 0.5
}

# ended_clean LABEL DIR: the checks that hold for any run that ended early.
ended_clean() {
    local d=$2
    want "$1: status failed" "$(field "$d/status.json" status)" failed
    want "...no .part is left" "$(parts "$d")" 0
    want "...no pg_dump error file is left" "$(yes_no "$d/.pgdump.err")" no
    want "...no process is left" "$(leftovers "$d")" 0
    ok_means_dump "$d"
}

# ok_means_dump DIR: status ok only with the dump it names in place.
ok_means_dump() {
    local d=$1 artifact
    [[ -f $d/status.json && $(field "$d/status.json" status) == ok ]] || return 0
    artifact=$(field "$d/status.json" artifact)
    if [[ -n $artifact && -s $artifact ]]; then return 0; fi
    bad "status ok in $d names a dump that is in place" "artifact '$artifact'"
}

clean_run() {
    local d="$TMP/clean"
    run_backup "$d" >/dev/null
    want "a whole run: exit 0" "$RC" 0
    want "...status ok" "$(field "$d/status.json" status)" ok
    want "...its dump is in place" "$(yes_no "$(field "$d/status.json" artifact)")" yes
    want "...no .part is left" "$(parts "$d")" 0
    want "...no pg_dump error file is left" "$(yes_no "$d/.pgdump.err")" no
    want "...no process is left" "$(leftovers "$d")" 0
    says "...pg_dump runs under the backup's session name" "$(<"$d/stub.log")" \
        "exec -e PGAPPNAME=sentinel-backup stub-pg pg_dump"
}

# A slow dump and a slow df stay inside the default limits (1800 s and 30 s).
slow_but_healthy() {
    local d="$TMP/slow"
    run_backup "$d" STUB_DUMP_SLEEP_S=3 STUB_SLOW=df STUB_ARG=-Pm STUB_SLOW_S=4 >/dev/null
    want "a slow dump and a slow df: status ok" "$(field "$d/status.json" status)" ok
    ok_means_dump "$d"
}

# stopped_mid_dump SIGNAL CODE TARGET: SIGNAL to the shell (pid) or its process
# group (group) while pg_dump is writing.
stopped_mid_dump() {
    local sig=$1 code=$2 target=$3 d="$TMP/$1-$3" label
    label="SIG$sig to the $target mid-dump"
    start_backup "$d" STUB_DUMP_SLEEP_S=60
    signal_run "$sig" "$target"
    want "$label: exit $code" "$RC" "$code"
    within "...the trap ran at once" "$TOOK" 0 10
    ended_clean "...$label" "$d"
    want "...no dump is kept" "$(dumps "$d")" 0
    want "...the detail names the signal" "$(field "$d/status.json" detail)" "stopped by SIG$sig"
    want "...exit_code records it" "$(field "$d/status.json" exit_code)" "$code"
    want "...the session is ended before the dump and after the stop" \
        "$(grep -cF -- "$SQL_END" "$d/stub.log")" 2
    says "...and logged" "$(<"$d/run.log")" "ended 1 database session(s) of the dump"
}
term_pid()   { stopped_mid_dump TERM 143 pid; }
term_group() { stopped_mid_dump TERM 143 group; }
hup_pid()    { stopped_mid_dump HUP 129 pid; }
hup_group()  { stopped_mid_dump HUP 129 group; }
int_pid()    { stopped_mid_dump INT 130 pid; }
int_group()  { stopped_mid_dump INT 130 group; }

# A signal with no trap still records a failure, never the old "completed".
untrapped_signal() {
    local d="$TMP/usr1"
    start_backup "$d" STUB_DUMP_SLEEP_S=60
    signal_run USR1 pid
    ended_clean "SIGUSR1 mid-dump" "$d"
    want "...the detail says it aborted" "$(field "$d/status.json" detail)" \
        "aborted before completion"
}

# A second SIGTERM while the trap ends the session can't cut the cleanup short.
second_signal() {
    local d="$TMP/twice"
    start_backup "$d" STUB_DUMP_SLEEP_S=60 STUB_PSQL_SLEEP_S=4
    kill -TERM "$PID"
    sleep 1
    signal_run TERM pid
    want "a second SIGTERM during cleanup: exit 143" "$RC" 143
    ended_clean "...a second SIGTERM during cleanup" "$d"
    want "...the detail names the first" "$(field "$d/status.json" detail)" "stopped by SIGTERM"
    want "...no status.json.part is left" "$(yes_no "$d/status.json.part")" no
}

# After the dump, a signal waits for the step running (here gzip -t).
after_the_dump() {
    local d="$TMP/gzip-t"
    AWAIT=stub.mark start_backup "$d" STUB_SLOW=gzip STUB_ARG=-t STUB_SLOW_S=3
    signal_run TERM pid
    want "SIGTERM during gzip -t: exit 143" "$RC" 143
    within "...it waited for gzip -t" "$TOOK" 1 10
    ended_clean "...SIGTERM during gzip -t" "$d"
    want "...no dump is kept" "$(dumps "$d")" 0
}

# The copy step's calls stay in the run's process group.
copy_stopped() {
    local d="$TMP/copy" c="$SHARE/copy"
    [[ -n $SHARE ]] || { echo "  skip  copy_stopped: no /dev/shm mountpoint"; return; }
    mkdir -p "$c"
    AWAIT=stub.mark start_backup "$d" SENTINEL_BACKUP_COPY_DIR="$c" \
        STUB_SLOW=cp STUB_SLOW_S=60
    signal_run TERM group
    want "SIGTERM to the group during the copy: exit 143" "$RC" 143
    within "...it ended at once" "$TOOK" 0 10
    want "...status failed" "$(field "$d/status.json" status)" failed
    want "...no process is left" "$(leftovers "$d")" 0
    want "...the finished dump stays" "$(dumps "$d")" 1
    want "...no local .part is left" "$(parts "$d")" 0
}

# A SIGKILL runs no trap, so the .part stays until the next run takes the lock.
killed_then_swept() {
    local d="$TMP/kill" before out left old=sentinel-20260101T000000Z.sql.gz
    mkdir -p "$d"
    printf 'CREATE TABLE public.check_runs (id integer);\n' | gzip > "$d/$old"
    printf '{"status":"ok","finished_at":"2020-01-01T00:00:00+00:00"}' > "$d/status.json"
    before=$(<"$d/status.json")
    start_backup "$d" STUB_DUMP_SLEEP_S=60
    kill -KILL -- "-$PID"
    wait "$PID" 2>/dev/null
    sleep 0.5
    left=$(find "$d" -maxdepth 1 -name 'sentinel-*.part' -printf '%f\n')
    want "SIGKILL mid-dump: the .part stays" "$(parts "$d")" 1
    want "...status.json is left alone" "$(<"$d/status.json")" "$before"
    want "...no process is left" "$(leftovers "$d")" 0
    rm -f -- "$d/stub.pids"
    out=$(run_backup "$d")
    says "...the next run removes it" "$out" "removed $left, left by a run that was killed"
    want "...it is gone" "$(yes_no "$d/$left")" no
    want "...the older dump is kept" "$(yes_no "$d/$old")" yes
    want "...the next run is ok" "$(field "$d/status.json" status)" ok
    want "...with no pg_dump error file left" "$(yes_no "$d/.pgdump.err")" no
    ok_means_dump "$d"
}

dump_too_long() {
    local d="$TMP/dump-limit"
    run_backup "$d" STUB_DUMP_SLEEP_S=60 SENTINEL_BACKUP_DUMP_TIMEOUT_S=2 >/dev/null
    want "a dump past its limit: exit 1" "$RC" 1
    within "...the limit ended it" "$TOOK" 1 10
    ended_clean "...a dump past its limit" "$d"
    want "...and says why" "$(field "$d/status.json" detail)" "pg_dump ran past 2s and was stopped"
    want "...the session is ended before the dump and after the stop" \
        "$(grep -cF -- "$SQL_END" "$d/stub.log")" 2
}

# A client that ignores SIGTERM is killed by timeout's -k 10.
dump_ignores_term() {
    local d="$TMP/deaf"
    run_backup "$d" STUB_DUMP_SLEEP_S=60 STUB_IGNORE_TERM=1 \
        SENTINEL_BACKUP_DUMP_TIMEOUT_S=2 >/dev/null
    within "a dump that ignores SIGTERM: KILL 10 s later ended it" "$TOOK" 11 25
    ended_clean "...a dump that ignores SIGTERM" "$d"
    says "...and says why" "$(field "$d/status.json" detail)" "pg_dump ran past 2s"
}

# pg_dump's own failures, including a 137 well inside the limit (the OOM killer).
dump_fails() {
    local d code
    for code in 1 137; do
        d="$TMP/fail-$code"
        run_backup "$d" STUB_DUMP_EXIT="$code" > "$d.out"
        want "pg_dump exits $code: exit 1" "$RC" 1
        ended_clean "...pg_dump exits $code" "$d"
        want "...no dump is kept" "$(dumps "$d")" 0
        want "...and says so" "$(field "$d/status.json" detail)" "pg_dump failed (exit $code)"
        says "...with pg_dump's own error" "$(<"$d.out")" "stub failure"
    done
}

# A dump that fails a check is never kept or recorded as ok.
dump_checks() {
    local d="$TMP/noschema"
    run_backup "$d" STUB_DUMP_MODE=noschema >/dev/null
    ended_clean "a dump without the schema" "$d"
    want "...no dump is kept" "$(dumps "$d")" 0
    says "...and says why" "$(field "$d/status.json" detail)" "does not contain the check_runs"
    d="$TMP/corrupt"
    run_backup "$d" STUB_FAIL=gzip STUB_ARG=-t >/dev/null
    ended_clean "a dump failing gzip -t" "$d"
    want "...no dump is kept" "$(dumps "$d")" 0
    want "...and says why" "$(field "$d/status.json" detail)" "dump failed gzip integrity check"
    d="$TMP/rename"
    run_backup "$d" STUB_FAIL=mv STUB_ARG='*.sql.gz.part' >/dev/null
    ended_clean "a dump whose rename fails" "$d"
    want "...no dump is kept" "$(dumps "$d")" 0
}

inspect_hangs() {
    local d="$TMP/inspect"
    run_backup "$d" STUB_INSPECT_HANG=1 >/dev/null
    want "a stuck docker inspect: exit 1" "$RC" 1
    within "...10 s ended it" "$TOOK" 9 25
    says "...and says why" "$(field "$d/status.json" detail)" "docker inspect gave no answer in 10s"
    want "...no process is left" "$(leftovers "$d")" 0
}

bad_dump_limits() {
    local d="$TMP/limits" value
    for value in abc 0 1000000 -5 1.5; do
        run_backup "$d" SENTINEL_BACKUP_DUMP_TIMEOUT_S="$value" >/dev/null
        says "DUMP_TIMEOUT_S=$value is refused" "$(field "$d/status.json" detail)" \
            "DUMP_TIMEOUT_S must be whole seconds"
    done
    want "...before any docker call" "$(yes_no "$d/stub.log")" no
}

# --check and a run that finds the lock held record nothing.
check_and_lock() {
    local d="$TMP/quiet" before holder
    mkdir -p "$d"
    printf '{"status":"ok","finished_at":"2020-01-01T00:00:00+00:00"}' > "$d/status.json"
    before=$(<"$d/status.json")
    RUN_ARGS=(--check)
    run_backup "$d" > "$d.out"
    RUN_ARGS=()
    says "--check ran as a check" "$(<"$d.out")" "not taking a backup"
    want "...status.json is left alone" "$(<"$d/status.json")" "$before"
    setsid flock "$d/.backup.lock" sleep 20 &
    holder=$!
    for _ in {1..50}; do flock -n "$d/.backup.lock" true || break; sleep 0.1; done
    run_backup "$d" >/dev/null
    kill -- "-$holder" 2>/dev/null
    wait "$holder" 2>/dev/null
    want "a held lock: status.json is left alone" "$(<"$d/status.json")" "$before"
    want "...no dump is taken" "$(dumps "$d")" 0
}

# A run under the lock ends any backup session an earlier run left in Postgres,
# before its own dump, and says so only when it ended one.
leftover_session() {
    local d="$TMP/leftover"
    run_backup "$d" > "$d.out"
    want "a session left by an earlier run: the run is ok" "$(field "$d/status.json" status)" ok
    says "...it is ended before the dump" "$(grep -m1 -E ' (psql|pg_dump) ' "$d/stub.log")" \
        "$SQL_END"
    says "...and logged" "$(<"$d.out")" "ended 1 database session(s) left by an earlier run"
    d="$TMP/no-leftover"
    run_backup "$d" STUB_PSQL_ROWS=0 > "$d.out"
    if grep -q "left by an earlier run" "$d.out"; then
        bad "no session left: nothing is logged" "$(<"$d.out")"
    else
        ok "no session left: nothing is logged"
    fi
    d="$TMP/psql-down"
    run_backup "$d" STUB_PSQL_FAIL=1 > "$d.out"
    want "psql fails: the run is still ok" "$(field "$d/status.json" status)" ok
    says "...and the failure is logged" "$(<"$d.out")" \
        "could not end the database session(s) left by an earlier run"
}

# A docker client killed from outside exits 137 inside the limit, and its
# pg_dump may still hold locks, so the session is ended after any failed dump.
client_killed() {
    local d="$TMP/client-killed" pid
    start_backup "$d" STUB_DUMP_SLEEP_S=60
    read -r pid < "$d/stub.pids"
    kill -KILL "$pid"
    RC=0
    wait "$PID" || RC=$?
    sleep 0.5
    want "the docker client killed from outside: exit 1" "$RC" 1
    ended_clean "...the docker client killed" "$d"
    want "...and says so" "$(field "$d/status.json" detail)" "pg_dump failed (exit 137)"
    want "...the session is ended before and after the dump" \
        "$(grep -cF -- "$SQL_END" "$d/stub.log")" 2
}

# SIGKILL to the shell alone leaves its dump running as orphans. They don't hold
# the lock, and the next run ends their session and sweeps their .part.
killed_alone() {
    local d="$TMP/kill-alone" orphan out
    start_backup "$d" STUB_DUMP_SLEEP_S=60
    read -r orphan < "$d/stub.pids"
    kill -KILL "$PID"
    wait "$PID" 2>/dev/null
    sleep 0.5
    out=$(run_backup "$d")
    # The stand-in pg_dump doesn't die when its session is ended, as a real one would.
    kill -KILL "$orphan" 2>/dev/null
    if grep -q "another backup.sh run holds" <<<"$out"; then
        bad "SIGKILL to the shell alone: the next run is not locked out" "$out"
    else
        ok "SIGKILL to the shell alone: the next run is not locked out"
    fi
    want "...the next run is ok" "$(field "$d/status.json" status)" ok
    says "...it ends the orphan's session" "$out" "left by an earlier run"
    says "...and sweeps its .part" "$out" "left by a run that was killed"
    sleep 0.5
    want "...no process is left once the orphan ends" "$(leftovers "$d")" 0
}

# The trap records the run before the slow session call, so a SIGKILL during
# that call loses nothing.
status_first() {
    local d="$TMP/status-first"
    start_backup "$d" STUB_DUMP_SLEEP_S=60 STUB_PSQL_SLEEP_S=4
    kill -TERM "$PID"
    sleep 1.5
    want "SIGTERM, slow session call: failed is recorded during the call" \
        "$(field "$d/status.json" status)" failed
    kill -KILL -- "-$PID" 2>/dev/null
    wait "$PID" 2>/dev/null
    want "...and stays after a SIGKILL there" "$(field "$d/status.json" detail)" \
        "stopped by SIGTERM"
    want "...no .part is left" "$(parts "$d")" 0
}

# --check refuses a host that lacks a tool a run needs (here pkill).
check_needs_tools() {
    local d="$TMP/no-pkill" bin="$TMP/no-pkill-bin" f
    mkdir -p "$bin"
    for f in /usr/bin/* /bin/*; do
        [[ ${f##*/} == pkill || -e $bin/${f##*/} ]] || ln -s "$f" "$bin/${f##*/}"
    done
    RUN_ARGS=(--check)
    run_backup "$d" "PATH=$BIN:$bin" > "$d.out"
    RUN_ARGS=()
    want "--check without pkill: exit 1" "$RC" 1
    says "...and says why" "$(<"$d.out")" "pkill not found"
}

# stall_result NAME LOW HIGH WANT: check one stalled run that run_bg started.
stall_result() {
    local d="$TMP/stall-$1"
    within "a stalled $1: the limit ended it" "$(<"$d.took")" "$2" "$3"
    want "...exit 1" "$(<"$d.rc")" 1
    says "...and says why" "$(field "$d/status.json" detail)" "$4"
    want "...no process is left" "$(leftovers "$d")" 0
    want "...no dump runs" "$(grep -c pg_dump "$d/stub.log")" 0
}

# Calls into a stalled dump folder, as a share gives them, each under the 30 s
# share limit. They run side by side. A stalled mkdir waits twice, since the
# EXIT trap's own mkdir waits out the limit too.
stalls() {
    local s="$TMP/stall"
    run_bg "$s-df-free" STUB_HANG=df STUB_ARG=-Pm
    run_bg "$s-df-all" STUB_HANG=df SENTINEL_BACKUP_REQUIRE_MOUNT=1
    run_bg "$s-mountpoint" STUB_HANG=mountpoint SENTINEL_BACKUP_REQUIRE_MOUNT=1 \
        SENTINEL_BACKUP_MOUNT_ROOT="$TMP"
    run_bg "$s-test" STUB_HANG=test
    run_bg "$s-mkdir" STUB_HANG=mkdir
    wait
    stall_result df-free 29 50 "df on $s-df-free failed or gave no answer in 30s"
    stall_result df-all 29 50 "df found no filesystem for $s-df-all"
    stall_result mountpoint 29 50 "$TMP is not a mountpoint, or gave no answer in 30s"
    stall_result test 29 50 "$s-test is not writable by"
    stall_result mkdir 59 80 "cannot create $s-mkdir, or it gave no answer in 30s"
}

# cleanup: stop anything a failed case left running, then remove the folders.
cleanup() {
    local p
    for p in $(grep -lsz -- "BACKUP_TEST_MARK=$TMP/" /proc/[0-9]*/environ | cut -d/ -f3); do
        kill -KILL "$p" 2>/dev/null
    done
    rm -rf -- "${TMP:?}"
    if [[ -n $SHARE ]]; then rm -rf -- "${SHARE:?}"; fi
}

# main [CASE...]: run the named cases, or all of them.
main() {
    local cases=("$@") case tool
    if ((${#cases[@]} == 0)); then
        cases=(clean_run slow_but_healthy term_pid term_group hup_pid hup_group int_pid
               int_group untrapped_signal second_signal after_the_dump copy_stopped
               killed_then_swept dump_too_long dump_ignores_term dump_fails dump_checks
               inspect_hangs bad_dump_limits check_and_lock leftover_session client_killed
               killed_alone status_first check_needs_tools stalls)
    fi
    command -v setsid >/dev/null 2>&1 || { echo "SKIP: setsid not available"; exit 0; }
    env --default-signal=INT true 2>/dev/null \
        || { echo "SKIP: env has no --default-signal (coreutils 8.31+)"; exit 0; }
    TMP=$(mktemp -d)
    SHARE=""
    if mountpoint -q /dev/shm 2>/dev/null; then
        SHARE=$(mktemp -d /dev/shm/sentinel-signal-test-XXXXXX)
    fi
    trap cleanup EXIT
    BIN=$TMP/bin
    mkdir -p "$BIN"
    ln -s "$PWD/$STUBS/docker" "$BIN/docker"
    for tool in "${PROBED[@]}"; do ln -s "$PWD/$STUBS/probe" "$BIN/$tool"; done
    for case in "${cases[@]}"; do "$case"; done
    if ((fails == 0)); then echo; echo "all backup-signal assertions passed"; exit 0; fi
    echo; echo "$fails FAILED"; exit 1
}

main "$@"

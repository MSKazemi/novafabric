#!/bin/sh
# prolog.sh and epilog.sh as root, with the spool of an ordinary user. Run by
# test_hpc_job_user_spool.py inside a throwaway container (it adds users and changes /srv).
#
#   $1  the shell that runs the scripts
#   $2  the forwarder to install; the default only succeeds. The real one has no server here,
#       so it fails, but it leaves its lock file in the spool, which shows who it ran as.
SH="${1:-sh}"
FORWARDER="${2:-/usr/bin/true}"
HPC=/hpc
BASE=/srv/spool
ALICE=2001
BOB=2002
failed=0

ok() { [ "$2" = "$3" ] || { echo "FAIL [$SH] $1: got '$2', want '$3'"; failed=1; }; }
has() { case "$2" in *"$3"*) ;; *) echo "FAIL [$SH] $1: '$2' does not contain '$3'"; failed=1 ;; esac; }
as() { uid="$1"; shift; setpriv --reuid "$uid" --regid "$uid" --clear-groups "$@" 2>/dev/null; }
can() { if "$@" >/dev/null 2>&1; then echo yes; else echo no; fi; }
meta() { stat -c '%u %a' "$1" 2>/dev/null || echo none; }
hook() { # hook <prolog|epilog> <job> <uid> [NAME=value...]
    script="$1" job="$2" uid="$3"; shift 3
    env -i PATH=/opt/nf:/usr/sbin:/usr/bin:/sbin:/bin SLURM_JOB_ID="$job" SLURM_JOB_UID="$uid" \
        NOVAFABRIC_ENV_FILE=/none NOVAFABRIC_SPOOL_BASE="$BASE" NOVA_NATS_URL=tls://nf:s3cretpw@127.0.0.1:1 \
        NOVAFABRIC_EPILOG_DRAIN_TIMEOUT=2 "$@" "$SH" "$HPC/$script.sh" 2>&1
    ok "$script exit status, job $job" $? 0
}
log_of() { cat "$BASE/$1.epilog.log" 2>/dev/null; }

# Seconds a command takes; what it prints goes to $OUT.
timed() { t0=$(date +%s); OUT=$("$@"); echo $(($(date +%s) - t0)) > /tmp/took; }

rm -rf /srv/* /opt/nf
mkdir -p /opt/nf
id alice >/dev/null 2>&1 || { useradd -u $ALICE -m alice; useradd -u $BOB -m bob
    groupadd -g 2100 project; usermod -aG project alice; }
install -m 0755 "$FORWARDER" /opt/nf/novafabric-spool-forwarder
echo untouched > /etc/victim; chmod 600 /etc/victim
# The container has no syslog: what the scripts tell it is kept here.
printf '#!/bin/sh\necho "$*" >> /tmp/syslog\n' > /opt/nf/logger; chmod 755 /opt/nf/logger

# A new job: the directory is its user's, everything around it is root's.
ok "prolog says nothing" "$(hook prolog 1 $ALICE)" ""
ok "base" "$(meta $BASE)" "0 711"
ok "job directory" "$(meta $BASE/1)" "$ALICE 700"
ok "settings file" "$(meta $BASE/1.conf)" "0 644"
ok "the job's user writes" "$(can as $ALICE sh -c "echo e > $BASE/1/00000000000000000000.jsonl")" yes
ok "the job's user renames it" "$(can as $ALICE mv $BASE/1 $BASE/9)" no
ok "the job's user adds to the base" "$(can as $ALICE mkdir $BASE/9)" no
ok "another user reads" "$(can as $BOB cat $BASE/1/00000000000000000000.jsonl)" no
ok "another user lists" "$(can as $BOB ls $BASE/1)" no
ok "another user writes" "$(can as $BOB touch $BASE/1/x)" no
ok "another user lists the base" "$(can as $BOB ls $BASE)" no

# A second job of an array has its own id and its own directory.
hook prolog 2 $ALICE
ok "array task" "$(meta $BASE/2) $(ls $BASE/2 | wc -l)" "$ALICE 700 0"

# The user plants links and a FIFO where root used to read, write and remove.
as $ALICE sh -c "cd $BASE/2 && ln -s /etc/victim epilog.log && ln -s /etc/victim novafabric-job.conf &&
    mkfifo hpc-hub.pid && ln -s /etc/victim hpc-hub.log && echo '{\"last_ack_seq\":9}' > checkpoint.json"
hook epilog 2 $ALICE
ok "victim" "$(meta /etc/victim) $(cat /etc/victim)" "0 600 untouched"
ok "planted files stay" "$(ls $BASE/2 | grep -v '^forwarder.lock$' | tr '\n' ' ')" \
    "checkpoint.json epilog.log hpc-hub.log hpc-hub.pid novafabric-job.conf "
ok "log" "$(meta $BASE/2.epilog.log)" "0 600"
if [ "$FORWARDER" = /usr/bin/true ]; then
    has "drain" "$(log_of 2)" "spool $BASE/2 drained"
else
    has "drain" "$(log_of 2)" "spool drain failed: exit 1; spool $BASE/2 kept"
    ok "the forwarder ran as the user" "$(stat -c %u $BASE/2/forwarder.lock)" $ALICE
fi
ok "password in the log" "$(log_of 2 | grep -c s3cretpw)" 0

# Requeued: the same id and user find the same directory, with what was not sent.
before=$(stat -c %i $BASE/1)
ok "requeue says nothing" "$(hook prolog 1 $ALICE)" ""
ok "requeue" "$(stat -c %i $BASE/1) $(cat $BASE/1/00000000000000000000.jsonl)" "$before e"

# The id was used by another user before (Slurm's counter was reset).
has "reused id" "$(hook prolog 1 $BOB)" "kept as $BASE/1.kept."
ok "reused id" "$(meta $BASE/1) $(ls $BASE/1 | wc -l)" "$BOB 700 0"
ok "the first user's event" "$(cat $BASE/1.kept.*/00000000000000000000.jsonl) $(meta $BASE/1.kept.*)" "e $ALICE 700"

# What the prolog up to v0.123.0 made: owned by root, with its own files inside.
chmod 755 $BASE
mkdir -m 755 $BASE/3 $BASE/4; echo e > $BASE/3/novafabric-job.conf
hook epilog 3 $ALICE
has "old layout, job started before the upgrade" "$(log_of 3)" "belongs to user 0, not to the job's user"
has "old layout" "$(hook prolog 3 $ALICE)" "kept as $BASE/3.kept."
ok "old layout" "$(meta $BASE/3) $(cat $BASE/3.kept.*/novafabric-job.conf)" "$ALICE 700 e"
hook prolog 4 $ALICE
ok "old layout, empty" "$(meta $BASE/4)" "$ALICE 700"

# The user is removed while the job runs.
hook prolog 5 4001
hook epilog 5 4001
ok "removed user" "$(meta $BASE/5)" "4001 700"
[ "$FORWARDER" = /usr/bin/true ] || ok "removed user drains" "$(stat -c %u $BASE/5/forwarder.lock)" 4001

# A job of root.
hook prolog 6 0
hook epilog 6 0
ok "root's job" "$(meta $BASE/6)" "0 700"
has "root's job" "$(log_of 6)" "spool $BASE/6 "

# What the forwarder is told. A forwarder that does not know --run-as refuses it (exit 2)
# before it touches the spool.
printf '#!/bin/sh\necho "args: $*"\nexit 2\n' > /opt/nf/old
chmod 755 /opt/nf/old
hook prolog 7 $ALICE
hook epilog 7 $ALICE NOVAFABRIC_SPOOL_FORWARDER=old
has "user and groups" "$(log_of 7)" "args: --spool $BASE/7 --run-as $ALICE:$ALICE,2100 --max-drain-bytes 268435456 --drain-until-empty"
has "older forwarder" "$(log_of 7)" "spool drain failed: exit 2; spool $BASE/7 kept"
hook epilog 5 4001 NOVAFABRIC_SPOOL_FORWARDER=old
has "removed user's groups" "$(log_of 5)" "--run-as 4001:65534 "
hook epilog 7 $ALICE NOVAFABRIC_SPOOL_FORWARDER=old NOVAFABRIC_EPILOG_DRAIN_MAX_BYTES=5
has "byte limit" "$(log_of 7)" "--max-drain-bytes 5 "
hook epilog 6 0 NOVAFABRIC_SPOOL_FORWARDER=old
has "root's job is not another user" "$(log_of 6)" "args: --spool $BASE/6 --drain-until-empty"
if [ "$FORWARDER" != /usr/bin/true ]; then
    hook epilog 7 $ALICE NOVAFABRIC_SPOOL_NATS_CA=/etc/victim
    has "closed certificate" "$(log_of 7)" "cannot read --nats-ca"
fi

# A base that others can change is not used, by either script.
refused() { # refused <what> <reason>
    has "$1, prolog" "$(hook prolog 8 $ALICE)" "$2"
    has "$1, epilog" "$(hook epilog 8 $ALICE)" "$2"
    ok "$1, nothing made" "$(ls -A "$BASE" | grep -c '^8')" 0
}
BASE=/srv/b1; mkdir -m 0777 $BASE;                    refused "0777" "other users can write to it"
BASE=/srv/b2; mkdir -m 1777 $BASE;                    refused "sticky" "other users can write to it"
BASE=/srv/b3; mkdir -m 0775 $BASE;                    refused "group" "other users can write to it"
BASE=/srv/b4; mkdir -m 0755 $BASE; chown bob $BASE;   refused "a user's" "belongs to user $BOB"
BASE=/srv/b5; ln -s /etc $BASE;                       refused "link" "symbolic links"
mkdir -m 0777 /srv/p; mkdir -m 0755 /srv/p/b;
BASE=/srv/p/b;                                        refused "open parent" "other users can write to /srv/p"
ok "/etc is unchanged" "$(ls -d /etc/8* 2>/dev/null) $(meta /etc)" " 0 755"

# The base is made in a directory where a user has put a link in the way. Nothing is made
# behind it.
mkdir -m 1777 /srv/t; mkdir /srv/bob; chown $BOB /srv/bob
for dir in /srv/t /srv/bob; do
    as $BOB ln -s /etc $dir/x
    BASE=$dir/x/nf
    has "link above a new base" "$(hook prolog 8 $ALICE)" "$BASE is not used: $dir/x "
    ok "nothing made behind the link" "$(ls -d /etc/nf 2>/dev/null)" ""
done
as $BOB ln -s /etc/nf /srv/t/y
BASE=/srv/t/y
has "link in place of a new base" "$(hook prolog 8 $ALICE)" "runs without a NovaFabric spool"
ok "nothing made through the link" "$(ls -d /etc/nf 2>/dev/null)" ""
BASE=/srv/new/a/b
ok "new parents" "$(hook prolog 8 $ALICE)" ""
ok "new parents, modes" "$(meta /srv/new), $(meta /srv/new/a), $(meta $BASE), $(meta $BASE/8)" \
    "0 755, 0 755, 0 711, $ALICE 700"
BASE=srv/relative
has "relative base" "$(hook prolog 8 $ALICE)" "not an absolute path"

# A base, or a directory above it, that keeps the user out.
BASE=/srv/closed; mkdir -m 0700 $BASE
has "closed base" "$(hook prolog 8 $ALICE)" "$BASE is closed to other users"
ok "closed base is used" "$(meta $BASE/8)" "$ALICE 700"
ok "closed base, job of root" "$(hook prolog 9 0)" ""
mkdir -m 0711 $BASE/b; BASE=$BASE/b
has "closed parent" "$(hook prolog 8 $ALICE)" "/srv/closed is closed to other users"

# A user whose name is another user's number.
echo "$ALICE:x:$BOB:$BOB::/:/bin/sh" >> /etc/passwd
BASE=/srv/spool
hook prolog 12 $ALICE
ok "numeric name, owner" "$(meta $BASE/12)" "$ALICE 700"
hook epilog 12 $ALICE NOVAFABRIC_SPOOL_FORWARDER=old
has "numeric name, groups" "$(log_of 12)" "--run-as $ALICE:$ALICE,2100 "
sed -i '$d' /etc/passwd

# Something mounted on the job's directory can name any owner (the test mounts a tmpfs).
BASE=/mnt/spool
ok "the mount names the user" "$(meta $BASE/9)" "$ALICE 700"
has "mount, prolog" "$(hook prolog 9 $ALICE)" "another filesystem is mounted on it"
hook epilog 9 $ALICE
has "mount, epilog" "$(log_of 9)" "another filesystem is mounted on it; not drained, kept"
ok "mount, no forwarder" "$(ls -A $BASE/9)" ""

# It can also never answer. The kernel then keeps the asking process, with its end of the
# pipe, even after SIGKILL: here a process in a session of its own stands for that.
BASE=/srv/spool
cat > /opt/nf/stat <<'EOS'
#!/bin/sh
case "$*" in
    */11) setsid sleep 40 & sleep 40 ;;
    *) exec /usr/bin/stat "$@" ;;
esac
EOS
chmod 755 /opt/nf/stat
mkdir -m 0700 $BASE/11; chown $ALICE $BASE/11
timed hook prolog 11 $ALICE
has "no answer, prolog" "$OUT" "it did not answer within 5 s"
[ "$(cat /tmp/took)" -lt 15 ] || ok "no answer, prolog time" "$(cat /tmp/took) s" "about 6 s"
timed hook epilog 11 $ALICE
has "no answer, epilog" "$(log_of 11)" "it did not answer within 5 s; not drained, kept"
[ "$(cat /tmp/took)" -lt 15 ] || ok "no answer, epilog time" "$(cat /tmp/took) s" "about 6 s"
rm /opt/nf/stat

# The same can happen to the forwarder, after which `timeout` is gone and it is not.
printf '#!/bin/sh\nexec sleep 20\n' > /opt/nf/stuck
cat > /opt/nf/timeout <<'EOS'
#!/bin/sh
case "$*" in
    *stuck*) shift 3; "$@" & sleep 1; exit 137 ;;
    *) exec /usr/bin/timeout "$@" ;;
esac
EOS
chmod 755 /opt/nf/stuck /opt/nf/timeout
hook epilog 7 $ALICE NOVAFABRIC_SPOOL_FORWARDER=stuck
has "survivor" "$(log_of 7)" "is still running, state S (sleeping): SIGKILL did not end it"
rm /opt/nf/timeout

# The default base, on a node that still has the one of up to v0.123.0. No spool there is
# touched; the prolog says so when it makes the new base, the epilog about its own job.
NEW=/var/spool/novafabric-jobs OLD=/tmp/novafabric BASE=
mkdir -m 0755 $OLD $OLD/21; echo e > $OLD/21/00000000000000000000.jsonl
has "old base, epilog, no new base" "$(hook epilog 21 $ALICE)" "$OLD/21 (of user 0); it was not drained, and is kept"
has "old base, first prolog" "$(hook prolog 22 $ALICE)" "earlier jobs stay in $OLD"
has "old base, syslog" "$(tail -n 1 /tmp/syslog)" "-t novafabric -p daemon.warning -- [prolog] spools are now in $NEW"
ok "default base" "$(meta $NEW) $(meta $NEW/22)" "0 711 $ALICE 700"
ok "old base, later prolog" "$(hook prolog 23 $ALICE)" ""
has "old base, epilog" "$(hook epilog 21 $ALICE)" "$OLD/21 (of user 0); it was not drained, and is kept"
# A real forwarder (the second argument) has no NATS server here, and that is told too.
ok "old base, job with a new spool" "$(hook epilog 23 $ALICE | grep -v "spool drain failed")" ""
ok "old base, job without any" "$(hook epilog 24 $ALICE)" ""
mkdir $OLD/23
has "a spool in both bases" "$(hook epilog 23 $ALICE)" "$OLD/23 (of user 0); it was not drained, and is kept"
has "a spool in both bases" "$(log_of ../../var/spool/novafabric-jobs/23)" "spool $NEW/23 "
ok "the old spool" "$(cat $OLD/21/*) $(meta $OLD/21)" "e 0 755"
BASE=$OLD
hook prolog 25 $ALICE
ok "a base that is set is kept" "$(meta $OLD/25)" "$ALICE 700"
rm -r $OLD $NEW; as $BOB mkdir -p $OLD/21; BASE=
has "a user's directory of that name, epilog" "$(hook epilog 21 $ALICE)" "$OLD/21 (of user $BOB); it was not drained"
ok "a user's directory of that name, another job" "$(hook epilog 22 $ALICE)" ""
ok "a user's directory of that name, prolog" "$(hook prolog 22 $ALICE)" ""
rm -r $OLD $NEW
as $BOB touch $OLD
ok "a user's file of that name" "$(hook epilog 21 $ALICE)" ""
rm $OLD

# The default base is on the disk of Slurm's own spool directory: said once.
mkdir /var/spool/slurmd
has "Slurm's disk" "$(hook prolog 22 $ALICE)" "$NEW is on the same disk as Slurm's SlurmdSpoolDir, /var/spool/slurmd"
ok "Slurm's disk, later prolog" "$(hook prolog 23 $ALICE)" ""
rm -r $NEW /var/spool/slurmd

# No inode is left for the epilog's log: the forwarder runs all the same.
BASE=/mnt/full
mkdir -m 0700 $BASE/31; chown $ALICE $BASE/31
i=0; while touch $BASE/f$i 2>/dev/null; do i=$((i+1)); done
out=$(hook epilog 31 $ALICE NOVAFABRIC_SPOOL_FORWARDER=old)
has "no inode" "$out" "$BASE/31.epilog.log cannot be written"
has "no inode, the forwarder ran" "$out" "job 31: spool drain failed: exit 2; spool $BASE/31 kept"
ok "no inode, log" "$(meta $BASE/31.epilog.log)" none

BASE=/tmp/nf-base
hook prolog 8 $ALICE
ok "under /tmp" "$(meta $BASE) $(meta $BASE/8)" "0 711 $ALICE 700"
rm -r $BASE

# A prolog that cannot do its work says so, and the job starts.
BASE=/srv/file; echo > $BASE
has "base is a file" "$(hook prolog 8 $ALICE)" "runs without a NovaFabric spool"
BASE=/srv/spool
has "no user id" "$(hook prolog 8 '')" "runs without a NovaFabric spool"
has "odd job id" "$(hook prolog ../8 $ALICE)" "runs without a NovaFabric spool"
real_sh="$SH"; SH="setpriv --bounding-set -chown --inh-caps -chown $real_sh"
out=$(env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin SLURM_JOB_ID=8 SLURM_JOB_UID=$ALICE NOVAFABRIC_ENV_FILE=/none \
    NOVAFABRIC_SPOOL_BASE=$BASE $SH $HPC/prolog.sh 2>&1)
ok "chown refused, status" $? 0
SH="$real_sh"
has "chown refused" "$out" "cannot create it for user $ALICE"
ok "chown refused, nothing left" "$(meta $BASE/8)" none

[ "$failed" = 0 ] && echo "PASS [$SH]"
exit "$failed"
